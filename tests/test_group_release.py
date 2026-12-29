"""Every other unit sent back with none named (sizeup/cad/grouprelease.py, #1613). Invented data only: a scripted feed,
made-up places, talkgroups and words."""

from __future__ import annotations

import pytest

from sizeup.cad.feed import load_cfg
from sizeup.cad.grouprelease import group_words
from sizeup.cad.lists import load
from sizeup.cad.statushints import Phrases
from tests.test_auto_release import WHO, by_hand, control, own_call, says, steps, undo
from tests.test_early_accept import on_call, release, restart
from tests.test_full_department import R
from tests.test_incident_sources import T0
from tests.test_opchannel import ROWS, TG31

pytestmark = pytest.mark.hand_dispatch_gate
P = Phrases(load_cfg(load()).units)
UNITS = ("E58", "E60", "E61", "R40")
BACK = "The remaining units are going to service."
ASKS = "All other units can go back in service."


@pytest.fixture
def rig(tmp_path):
    r = R(tmp_path)
    r.cad.source_rows = lambda: ROWS
    return r


def call(rig, units=UNITS, on_scene="E58") -> int:
    """Our own call, one rig on location."""
    iid = own_call(rig, units)
    if on_scene:
        rig.at(60)
        by_hand(rig, on_scene, "OL")
    return iid


def two_calls(rig) -> tuple[int, int]:
    a = call(rig)
    rig.at(100)
    rig.county(units=("E62", "E63"), eid="B1", location="88 Invented Avenue", kind="ALARM/COMM")
    b = rig.cad.store.one("SELECT MAX(id) AS i FROM incidents")["i"]
    assert b != a
    return a, b


def line(rig, n, dt, text, tg=307, rig_=""):
    says(rig, f"{tg}-{n}-call_{n}-t0", dt, text, tg=tg, rig_=rig_)


def ctl(rig, n, dt, text, tg=307):
    control(rig, f"{tg}-{n}-call_{n}-t0", dt, text, tg=tg)


def back(rig, dt, n=1, who="E58", words=ASKS, said=BACK, tg=307):
    """A unit sends the others back, and 60 Control says it too."""
    line(rig, n, dt, words, tg=tg, rig_=who)
    ctl(rig, n + 1, dt + 8, said, tg=tg)


def questions(rig, iid):
    return [s for s in steps(rig, iid, "release?") if not s["undone"]]


# -- the words ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    BACK, ASKS, "The remaining units are going to service 1412.", "All other units can go back into service. 1355.",
    "All others can go back in the service 1318.", "Everybody else can return.", "Everyone else can go back.",
    "Other units 10-8.", "Other units in service.", "All others back in service 1:28.", "Return all other units.",
    "Remaining units, you can return to quarters.", "The rest of the units can go back in service.",
    "All remaining units are clear.", "All other units are available.", "All units back in service.",
    "All the units can return 2036.", "All of the units can return 20:36.", "The balance back in service.",
    "The balance and everybody else can return.", "Alarm reset and holding, all units back in service.",
    "Alarm reset and holding all units back in service.",
    "Holding yourself and Engine 61. All others can go back in the service 1318.",
    "Holding with Engine 61 and Tower Ladder 2 for ventilation. All the units can return 2036.",
    "Going to hold with Engine 61 and myself, the balance of Port Chester can return.",
    "I'm holding with 60, 63 and the Rescue. The balance back in service.",
    "The only in 60 Tower Ladder 2. All others can go back into service. 1355.",
    "Negative readings, 614 is going to wake utility. The remaining units are going to service 1412.",
    "No fire, burnt toast on the stove. All units can go back in service.",
    "We have no readings in the house. We're going to wait here for the gas company. "
    "You can have all the units go back in service.",
])
def test_words_heard(text):
    assert group_words(text, P)


@pytest.mark.parametrize("text", [
    # a question, a wish or a permission still open
    "Can the remaining units go back in service?", "Can the remaining units go back in service",
    "Can we have all other units go back", "Should all other units go back", "Do you want all other units in service",
    "All other units, are you back in service?", "Are the remaining units going to service",
    "Have all other units returned to service", "Did all other units return", "We'd like all other units to return",
    "All units back in service, confirm.", "Requesting all other units return",
    # stand by, not yet, a condition
    "All other units stand by.", "All other units back in service. Stand by.", "Remaining units, not yet.",
    "All other units back in service, not yet.", "Once Engine 61 is on scene all other units can return.",
    "All other units can return once Engine 61 is on scene.", "When we're done all other units can return.",
    "If it checks out all units can return.", "Hold on. Until then all units can return.",
    "After the utility all units can return.", "Unless you hear otherwise all units can return.",
    # a negative, a need, a hold on the units
    "All other units are not going back in service.", "No other units in service.", "Negative. All units back in service.",
    "Don't have all units go back in service.", "All other units back in service. We still need the ladder.",
    "All units back in service, send the ladder.", "All units back in service, start another engine.",
    "All other units respond.", "All other units are available to respond.", "Disregard, all units back in service.",
    "All other units can go back in service except the ladder.", "Hold all other units.",
    "Hold all remaining units in quarters.", "We're holding all other units in service.",
    "All units hold, all units back in service.", "All other units back in service will remain, the balance stays.",
    # a mayday, a place or a task after it, a dispatch, nobody sent
    "Mayday, all other units back.", "All other units get back.", "All other units return to the scene.",
    "All other units return to 12 Sample Road.", "All units clear the building.", "All units go back inside.",
    "All other units back in service in 10 minutes.", "All other units in service area.",
    "All other units be advised, road closed.", "Remaining units.", "Engine 61 back in service.",
    "Port Chester, all units, 10 Sample Road for a fire alarm.",
])
def test_words_that_send_nobody_back(text):
    assert not group_words(text, P)


# -- a unit says it, 60 Control answers -------------------------------------------------------------------------------


def test_the_units_still_on_their_way_come_off(rig):
    iid = call(rig)
    rig.at(100)
    by_hand(rig, "R40", "RS")                             # a person's, but long before the words
    rig.at(180)
    by_hand(rig, "E60", "RS")                             # a person's just before them
    back(rig, 200)
    assert on_call(rig, iid) == ["E58", "E60"]           # on location stays
    assert rig.status("E61") == "AV" and rig.status("R40") == "AV"
    s = steps(rig, iid, "status", "E61")[-1]
    assert s["source"] == "radio" and BACK in s["text"]
    assert any(e["text"].startswith("All other units back (60 Control") and e["text"].endswith("E61, R40 released")
               for e in rig.cad.full(iid)["events"])
    undo(rig, iid, s)
    assert "E61" in on_call(rig, iid) and rig.status("E61") == "DP"
    back(rig, 230, n=3)                                   # an undone release: never again
    assert "E61" in on_call(rig, iid)


def test_nobody_need_be_on_location(rig):
    iid = call(rig, on_scene="")
    back(rig, 200, said="Alarm reset and holding, all units back in service.")
    assert on_call(rig, iid) == ["E58"]                  # the speaker, still only dispatched


def test_a_units_word_alone_does_nothing(rig):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E58")
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


@pytest.mark.parametrize("answer", ["Engine 61, copy.", "60 Control copies, Engine 61.", "Engine 61, received, 1412."])
def test_confirmed_by_an_acknowledgement_the_speaker_stays(rig, answer):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E61")                   # not yet shown on location
    ctl(rig, 2, 210, answer)
    assert on_call(rig, iid) == ["E58", "E61"]


@pytest.mark.parametrize("answer", ["Engine six won, reseed.", "Copy.", "Sixty controls a copy of that."])
def test_a_misheard_answer_is_asked(rig, answer):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E61")
    ctl(rig, 2, 210, answer)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)["units"] == ["E60", "R40"]


@pytest.mark.parametrize("answer", ["Engine 60, copy.", "Engine 61, stand by.", "Engine 61, negative.",
                                    "Engine 61, copy, not yet.", "Engine 61, say again?", "Hold all units.",
                                    "Respond to a fire alarm."])
def test_not_a_confirmation(rig, answer):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E61")
    ctl(rig, 2, 210, answer)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


def test_an_answer_too_late_or_after_a_hold_does_nothing(rig):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E61")
    ctl(rig, 2, 230, "Sixty, reseed.")                    # misheard, and late
    ctl(rig, 3, 270, "Engine 61, copy.")
    line(rig, 4, 400, ASKS, rig_="E61")
    line(rig, 5, 405, "Disregard.", rig_="E58")
    ctl(rig, 6, 410, "Engine 61, copy.")
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


def test_the_answer_read_before_the_units_words(rig):
    """Speech-to-text finishes 60 Control's line first."""
    iid = call(rig)
    rig.at(200)
    rig.radio("307-1-call_1-t0", T0 + 200, "", rig="E61", unit="E61")
    ctl(rig, 2, 210, "Engine 61, copy.")
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ? WHERE id = '307-1-call_1-t0'", (ASKS,))
    rig.cad._on_text("307-1-call_1-t0")
    assert on_call(rig, iid) == ["E58", "E61"]


def test_the_speaker_read_after_60_controls_line_goes_back_on(rig):
    iid = call(rig)
    rig.at(200)
    rig.radio("307-1-call_1-t0", T0 + 200, "", rig="E61", unit="E61")
    ctl(rig, 2, 210, "Engine 58 will handle, all others back in service.")
    assert on_call(rig, iid) == ["E58"]
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ? WHERE id = '307-1-call_1-t0'", (ASKS,))
    rig.cad._on_text("307-1-call_1-t0")
    assert on_call(rig, iid) == ["E58", "E61"] and rig.status("E61") == "DP"


# -- whom the words keep ----------------------------------------------------------------------------------------------


def test_staging_stays(rig):
    iid = call(rig)
    by_hand(rig, "E60", rig.cad.auto._code("staging"))
    back(rig, 200)
    assert on_call(rig, iid) == ["E58", "E60"]


@pytest.mark.parametrize("words,stay", [
    ("Holding yourself and Engine 61. All others can go back in the service 1318.", ["E60", "E61"]),
    ("I'm holding with 60, 63 and the Rescue. The balance back in service.", ["E60", "E63", "R40"]),
    ("Going to hold with Engine 63 and myself, the balance of Port Chester can return.", ["E63"]),
    ("The only in 60 Engine 63. All others can go back into service. 1355.", ["E60", "E63"]),
    ("Holding the engine for overhaul. All other units can return.", ["E60", "E61", "E63"]),
])
def test_named_numbered_and_kinds_stay(rig, words, stay):
    iid = call(rig, ("E58", "E60", "E61", "E63", "R40"))
    line(rig, 1, 180, "Engine 60 on the air.", rig_="E60")     # "yourself": whoever was just talking
    back(rig, 200, n=2, words=words, said=words)
    assert on_call(rig, iid) == sorted({"E58", *stay})


HELD = ("E58", "E60", "E63", "TL2", "R40")


@pytest.mark.parametrize("words,offered", [
    ("You can hold tower 263 and Rescue 40, you can return the balance.", ["E60"]),        # joined: TL2 and E63
    ("You can hold Engine 63 and Rescue 71, you can return the balance.", ["E60", "TL2"]),  # no Rescue 71
    ("Holding Tower Ladder 72. All other units can return.", ["E60", "E63", "R40"]),
    ("Holding Rescue seventy one. All other units can return.", ["E60", "E63", "TL2"]),
    ("Holding one engine and one ladder, all other units can return.", ["R40"]),
])
def test_a_unit_misheard_or_counted_is_asked_without_its_kind(rig, words, offered):
    iid = call(rig, HELD)
    back(rig, 200, words=words, said=words)
    assert on_call(rig, iid) == sorted(HELD)
    p = release(rig, iid)
    assert sorted(p["units"]) == offered
    rig.cad.ma_return(iid, {"step": p["id"], "release": True, **WHO})
    assert on_call(rig, iid) == sorted({*HELD} - {*offered})


def test_units_cleanly_named_as_held_release_by_themselves(rig):
    iid = call(rig, HELD)
    words = "You can hold Tower Ladder 2 and Rescue 40, you can return the balance."
    back(rig, 200, words=words, said=words)
    assert on_call(rig, iid) == ["E58", "R40", "TL2"] and release(rig, iid) is None


@pytest.mark.parametrize("town,stay", [("Rye Brook", ["E58", "E60"]), ("Port Chester", ["E14", "E58"]),
                                       ("Elsewhere", ["E14", "E58", "E60"])])
def test_the_balance_of_one_town(rig, town, stay):
    iid = call(rig, ("E58", "E60", "E14"))
    back(rig, 200, words=f"The balance of {town} can return.", said=f"The balance of {town} can return.")
    assert on_call(rig, iid) == stay


def test_a_unit_needed_just_before_stays(rig):
    iid = call(rig)
    line(rig, 1, 180, "Have Engine 60 stay with us.", rig_="E58")
    back(rig, 200, n=2)
    assert on_call(rig, iid) == ["E58", "E60"]


def test_something_needed_just_before_is_asked(rig):
    iid = call(rig)
    line(rig, 1, 180, "We still need the ladder.", rig_="E58")
    back(rig, 200, n=2)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)


def test_an_alarm_holding_just_before_keeps_nobody(rig):
    iid = call(rig)
    line(rig, 1, 180, "Alarm reset and holding.", rig_="E58")
    back(rig, 200, n=2)
    assert on_call(rig, iid) == ["E58"]


# -- whose call -------------------------------------------------------------------------------------------------------


def nothing(rig, iid):
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


@pytest.mark.parametrize("who", ["2491", "E9909"])
def test_another_departments_radio_and_60_control_repeating_it(rig, who):
    """Their call is unknown to us, ours the only one open."""
    iid = call(rig)
    back(rig, 200, who=who)
    nothing(rig, iid)


def test_another_command_talking_then_60_control_alone(rig):
    iid = call(rig)
    line(rig, 1, 200, "2491 to 60 Control, the alarm is reset.", rig_="2491")
    ctl(rig, 2, 208, BACK)
    nothing(rig, iid)


def test_60_control_calling_another_command_then_the_words(rig):
    iid = call(rig)
    ctl(rig, 1, 200, "Sampleville command, go ahead.")
    ctl(rig, 2, 210, BACK)
    nothing(rig, iid)


def test_60_control_alone_with_ours_just_talking_there_is_asked(rig):
    iid = call(rig)
    line(rig, 1, 180, "Engine 58, the alarm panel is in the basement.", rig_="E58")
    ctl(rig, 2, 200, BACK)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)["units"] == ["E60", "E61", "R40"]


def test_60_control_naming_a_unit_on_the_call(rig):
    iid = call(rig)
    ctl(rig, 1, 200, "Engine 58 will handle, all others back in service.")
    assert on_call(rig, iid) == ["E58"]


def test_60_control_on_the_calls_own_channel(rig):
    iid = call(rig)
    rig.cad.opchan.assign(iid, TG31, "manual", T0 + 70, operator="Lt. Test")
    ctl(rig, 1, 200, BACK, tg=TG31)
    assert on_call(rig, iid) == ["E58"]


def test_another_departments_unit_on_our_call(rig):
    rig.cad.outside._county = ({"L9902": "Sampleville"}, {})
    iid = call(rig, on_scene="")
    rig.at(90)
    rig.county(units=(*UNITS, "L9902"), kind="ALARM/COMM", extra={"group_units": {"OURS": [*UNITS, "L9902"]}})
    assert [o["code"] for o in rig.cad.full(iid)["outside"]] == ["L9902"]
    back(rig, 200, who="L9902")
    assert on_call(rig, iid) == []                        # none of ours said it: all of ours were still on their way


def test_on_our_channel_while_the_call_is_worked_elsewhere_is_asked(rig):
    iid = call(rig)
    rig.cad.opchan.assign(iid, TG31, "manual", T0 + 70, operator="Lt. Test")
    back(rig, 200)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)


def test_two_open_calls_the_speaker_says_which(rig):
    a, b = two_calls(rig)
    back(rig, 200)
    assert on_call(rig, a) == ["E58"] and on_call(rig, b) == ["E62", "E63"] and release(rig, b) is None


def test_words_that_may_be_both_calls_are_asked_on_each(rig):
    a, b = two_calls(rig)
    ctl(rig, 1, 200, "Engine 58, Engine 62, all others back in service.")
    assert on_call(rig, a) == sorted(UNITS) and on_call(rig, b) == ["E62", "E63"]
    pa, pb = release(rig, a), release(rig, b)
    assert pa["units"] == ["E60", "E61", "R40"] and pb["units"] == ["E63"]
    rig.cad.ma_return(a, {"step": pa["id"], "release": True, **WHO})
    assert on_call(rig, a) == ["E58"] and release(rig, b) is None and on_call(rig, b) == ["E62", "E63"]


def test_a_second_call_with_no_units_yet_is_asked(rig):
    iid = call(rig)
    rig.at(150)
    rig.county(units=(), eid="B1", location="88 Invented Avenue", kind="ALARM/COMM")
    assert rig.iid("B1") != iid
    back(rig, 200)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)["units"] == ["E60", "E61", "R40"]


def test_nothing_while_pcfd_is_dispatching(rig):
    iid = call(rig)
    rig.cad.auto.set_mode("pcfd", "Lt. Test")
    back(rig, 200)
    nothing(rig, iid)


# -- asked ------------------------------------------------------------------------------------------------------------


def unsure(rig, dt, n=1):
    """60 Control's answer misheard."""
    line(rig, n, dt, ASKS, rig_="E58")
    ctl(rig, n + 1, dt + 8, "Sixty, reseed.")


def test_taken_from_the_question(rig):
    iid = call(rig)
    unsure(rig, 200)
    p = release(rig, iid)
    assert p["text"] == "All other units back: release E60, E61, R40?"
    out = rig.cad.ma_return(iid, {"step": p["id"], "release": True, **WHO})
    assert out["released"] == p["units"] and on_call(rig, iid) == ["E58"] and release(rig, iid) is None


@pytest.mark.parametrize("again", [230, 400])
def test_one_open_question_and_dismiss_answers_it(rig, again):
    iid = call(rig)
    unsure(rig, 200)
    unsure(rig, again, n=3)
    assert len(questions(rig, iid)) == 1
    rig.cad.ma_return(iid, {"step": release(rig, iid)["id"], "release": False, **WHO})
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None and not questions(rig, iid)


def test_a_folded_call_keeps_its_question(rig):
    old = call(rig, on_scene="")                           # (one a person worked is never folded)
    unsure(rig, 200)
    rig.at(230)
    rig.county(eid="B1", location="88 Invented Avenue", units=("E62",), kind="ALARM/COMM")
    kept = rig.iid("B1")
    rig.at(260)
    rig.change_("B1", units=(*UNITS, "E62"), aliases=("A1",))
    assert rig.cad.store.incident(old)["status"] == "closed"
    p = release(rig, kept)
    assert p and {"E60", "E61", "R40"} <= set(p["units"])
    rig.cad.ma_return(kept, {"step": p["id"], "release": True, **WHO})
    assert "E60" not in on_call(rig, kept) and release(rig, kept) is None


# -- after it ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,status", [("Engine 61 responding.", "RS"), ("Engine 61 on location.", "OL")])
def test_a_unit_that_says_it_again_goes_back_on(rig, text, status):
    iid = call(rig)
    back(rig, 200)
    assert "E61" not in on_call(rig, iid)
    line(rig, 3, 230, text, rig_="E61")
    assert "E61" in on_call(rig, iid) and rig.status("E61") == status
    back(rig, 400, n=4)
    assert "E61" in on_call(rig, iid)


@pytest.mark.parametrize("dt,text", [(1500, "Engine 61 responding."), (1500, "Engine 61 on location."),
                                     (230, "Engine 61 responding to headquarters."),
                                     (230, "Engine 61 responding back to quarters.")])
def test_later_or_going_home_puts_nobody_back(rig, dt, text):
    iid = call(rig)
    back(rig, 200)
    line(rig, 3, dt, text, rig_="E61")
    assert "E61" not in on_call(rig, iid)


@pytest.mark.parametrize("text", ["Correction, disregard. All units continue in.", "All units continue responding.",
                                  "Disregard that last."])
def test_60_control_taking_it_back(rig, text):
    iid = call(rig)
    back(rig, 200)
    assert on_call(rig, iid) == ["E58"]
    ctl(rig, 3, 240, text)
    assert on_call(rig, iid) == sorted(UNITS) and rig.status("E61") == "DP"


def test_taken_back_takes_the_question_too_but_not_later(rig):
    iid = call(rig)
    unsure(rig, 200)
    ctl(rig, 3, 230, "Correction, all units continue in.")
    assert release(rig, iid) is None
    back(rig, 400, n=4)
    ctl(rig, 6, 600, "Disregard.")                         # about something else by now
    assert on_call(rig, iid) == ["E58"]


def test_one_that_said_it_after_the_words_is_never_taken_off(rig):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E58")
    rig.at(208)
    rig.radio("307-2-call_2-t0", T0 + 208, "", unit="60 CTRL")
    line(rig, 3, 215, "Engine 61 responding.", rig_="E61")
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ?, dispatcher = 1 WHERE id = '307-2-call_2-t0'", (BACK,))
    rig.cad._on_text("307-2-call_2-t0")
    assert on_call(rig, iid) == ["E58", "E61"]


def test_said_twice_and_after_acknowledgements_and_the_countys_close(rig):
    iid = call(rig)
    back(rig, 200)
    n = len(steps(rig, iid))
    ctl(rig, 3, 215, BACK)
    line(rig, 4, 220, "Engine 61 received back in service", rig_="E61")
    assert on_call(rig, iid) == ["E58"] and len(steps(rig, iid)) == n
    rig.at(300)
    rig.change_(times={"dispatched": T0, "in_service": T0 + 290})
    assert rig.cad.store.incident(iid)["status"] == "closed"


def test_assumed_rigs_of_a_full_department_come_off_too(rig):
    rig.county()
    rig.at(34)
    rig.paged()
    iid = rig.iid()
    by_hand(rig, "E60", "OL")
    back(rig, 200, who="E60")
    assert on_call(rig, iid) == ["E60"]                    # (E60 signing on took the placeholder off)
    undo(rig, iid, steps(rig, iid, "status", "E61")[-1])
    assert "E61" in on_call(rig, iid)


# -- the whole of it --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("restarts", [False, True])
def test_the_whole_call(rig, restarts):
    """The engine at the scene never heard on location sends the others back, 60 Control repeats it with its number
    and a word misheard, three acknowledge (two as numbers alone)."""
    again = (lambda: restart(rig)) if restarts else (lambda: None)
    iid = call(rig, ("E14", "E60", "E61", "E62", "E63", "E64"), on_scene="E64")
    again()
    line(rig, 1, 600, "We have no readings in the house. We're going to wait here for the gas company. "
                      "You can have all the units go back in service.", rig_="E14")
    assert len(on_call(rig, iid)) == 6
    again()
    ctl(rig, 2, 608, "Negative readings, 614 is going to wake utility. The remaining units are going to service 1412.")
    assert on_call(rig, iid) == ["E14", "E64"] and rig.status("E14") == "DP" and rig.status("E64") == "OL"
    again()
    line(rig, 3, 620, "Engine 60 received back in service", rig_="E60")
    line(rig, 4, 628, "614 in service", rig_="E61")
    line(rig, 5, 636, "62 received", rig_="E62")
    assert on_call(rig, iid) == ["E14", "E64"] and release(rig, iid) is None
    assert sorted(s["unit"] for s in steps(rig, iid, "status") if s["status"] == "AV") == ["E60", "E61", "E62", "E63"]
    undo(rig, iid, steps(rig, iid, "status", "E63")[-1])
    assert on_call(rig, iid) == ["E14", "E63", "E64"]
