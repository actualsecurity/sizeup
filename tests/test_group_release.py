"""Every other unit sent back with none named (sizeup/cad/grouprelease.py, #1613). Invented data only: a scripted feed,
made-up places, talkgroups and words."""

from __future__ import annotations

import pytest

from sizeup.cad.feed import load_cfg
from sizeup.cad.grouprelease import group_words, kept, read, taken_back, town_names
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


AUTO = [
    BACK, ASKS, "The remaining units are going to service 1412.", "All other units can go back into service. 1355.",
    "All others can go back in the service 1318.", "Everybody else can return.", "Everyone else can go back.",
    "Other units 10-8.", "Other units in service.", "All others back in service 1:28.", "Return all other units.",
    "Remaining units, you can return to quarters.", "The rest of the units can go back in service.",
    "All other units are available.", "All units back in service.",
    "All the units can return 2036.", "All of the units can return 20:36.", "The balance back in service.",
    "The balance and everybody else can return.", "Alarm reset and holding, all units back in service.",
    "Alarm reset and holding all units back in service.",
    "Holding yourself and Engine 61. All others can go back in the service 1318.",
    "Holding with Engine 61 and Tower Ladder 2 for ventilation. All the units can return 2036.",
    "Going to hold with Engine 61 and myself, the balance of Port Chester can return.",
    "The only in 60 Tower Ladder 2. All others can go back into service. 1355.",
    "Negative readings, 614 is going to wake utility. The remaining units are going to service 1412.",
    "No fire, burnt toast on the stove. All units can go back in service.",
    "We have no readings in the house. We're going to wait here for the gas company. "
    "You can have all the units go back in service.",
    "Set off by cooking, reset and holding. All units can return 2038 7393 received.",
    "I know the apartment's been checked. All units are in service 13 to 15 hours.",
    "Malfunctioning system unable to reset. All units are going back in service. Nine thirty-seven. Sixteen.",
    "And set off by workers. All units are going to go back to service. All units go back in service, 1212 hours.",
    "Negative reading, negative odor. House has been checked. all units back in service.",
    "Negative readings, June 71 is going to wake utility. The remaining units are going to service 1:28.",
    "The only in 60 Tower Ladder 2. All others can go back into service. 1355.",
    "All other units back in service, thank you.",
    "All units back in service at this time, 60 Control.",
]
KINDS = [
    "All other units can go back in service, rescue continue in.",
    "All other units back in service, have the rescue continue.",
    "Leave us the rescue, all other units can go back in service.",
    "All other units can go back in service, rescue come in to the scene.",
    "All other units can go back in service, bring the rescue in.",
    "All other units can go back in service, rescue can proceed.",
    "All other units back in service. Rescue to the scene.",
]
ASK = KINDS + [
    "All remaining units are clear.",
    "All units are clear.",
    "I'm holding with 60, 63 and the Rescue. The balance back in service.",
    "Holding the engine for overhaul. All other units can return.",
    "Holding yourself in Engine 71. All others can go back in the service 1318.",
    "The only in 70 Tower Ladder 72. All others can go back into service. 1355.",
    "Have Engine 61 check the roof, all other units back in service.",
    "Get Engine 61 up here, all other units can return.",
    "All other units back in service and Engine 61 continue in.",
    "All other units can return to quarters for lunch.",
    "All other units back in service with the gas company.",
]
CHECKS = [
    "all other units available please advise",
    "all units clear that area",
    "make sure all units are clear",
    "get all units clear",
    "all other units, clear that hydrant",
    "PAR check, all units clear",
    "all units in service. That's the roll call.",
    "all units are in service and working",
    "all other units are in service at the scene",
    "all other units are available for the second alarm",
    "All units clear the channel.",
    "All units are in service here.",
]
NOTHING = CHECKS + [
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
]


@pytest.mark.parametrize("outcome,text", [*(("go", x) for x in AUTO), *(("ask", x) for x in ASK),
                                          *((None, x) for x in NOTHING)])
def test_words(outcome, text):
    got = read(text, P)[0]
    assert got == outcome if outcome else got in (None, "no")
    assert bool(group_words(text, P)) == bool(outcome)


@pytest.mark.parametrize("about_it,text", [
    (True, "Correction, disregard."),
    (True, "Disregard that last."),
    (True, "60 Control, correction."),
    (True, "Cancel that. All units continue responding."),
    (True, "All units continue in."),
    (False, "Engine 62, disregard."),
    (False, "Sampleville, disregard that last."),
    (False, "Correction, the time is 1412."),
    (False, "Disregard, respond to 12 Sample Road."),
    (False, "Correction on the address, 14 Sample Road."),
    (False, "Disregard the page."),
    (False, "Engine 61, continue in."),
    (True, "60 Control to Engine 58, disregard. All units continue in."),
    (True, "Disregard the last, all units continue in."),
    (True, "Disregard, all units continue in to the scene."),
    (True, "Disregard, the alarm has reactivated, all units continue in."),
    (True, "60 Control to Port Chester command, disregard, all units continue in."),
    (True, "Engine 58, disregard that, units continue in."),
    (True, "All units continue into the scene."),
    (False, "Engine 71, disregard, all units continue in."),
    (False, "All units continue to go back in service."),
])
def test_what_takes_the_words_back(about_it, text):
    assert taken_back(text, P) == about_it


# -- a unit says it, 60 Control answers -------------------------------------------------------------------------------


def test_the_units_still_on_their_way_come_off(rig):
    iid = call(rig)
    rig.at(100)
    by_hand(rig, "R40", "RS")                             # a person's, but long before the words
    rig.at(180)
    by_hand(rig, "E60", "RS")                             # a person's just before them
    back(rig, 200)
    assert on_call(rig, iid) == ["E58", "E60"]           # on location stays
    assert rig.status("E61") == "AQ" and rig.status("R40") == "AV"     # E61 never went (#1655); R40 responded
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
    offered = ["R40"] if "Engine" in answer else ["E60", "R40"]     # a kind named in either line stays out
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)["units"] == offered


@pytest.mark.parametrize("answer", ["Copy Engine 58.", BACK])
@pytest.mark.parametrize("words", KINDS + CHECKS)
def test_a_kind_or_a_check_never_goes_by_itself(rig, words, answer):
    """The engine on location says it, 60 Control answers."""
    iid = call(rig)
    line(rig, 1, 200, words, rig_="E58")
    ctl(rig, 2, 208, answer)
    assert on_call(rig, iid) == sorted(UNITS)
    p = release(rig, iid)
    assert p is None if words in CHECKS else p is None or "R40" not in p["units"]


@pytest.mark.parametrize("words", KINDS)
def test_a_kind_said_by_60_control_is_left_out_of_the_question(rig, words):
    iid = call(rig)
    back(rig, 200, said=words)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)["units"] == ["E60", "E61"]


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
    ("Going to hold with Engine 63 and myself, the balance of Port Chester can return.", ["E63"]),
    ("The only in 60 Engine 63. All others can go back into service. 1355.", ["E60", "E63"]),
])
def test_named_numbered_and_kinds_stay(rig, words, stay):
    iid = call(rig, ("E58", "E60", "E61", "E63", "R40"))
    line(rig, 1, 180, "Engine 60 on the air.", rig_="E60")     # "yourself": whoever was just talking
    back(rig, 200, n=2, words=words, said=words)
    assert on_call(rig, iid) == sorted({"E58", *stay})


HELD = ("E58", "E60", "E63", "TL2", "R40")


@pytest.mark.parametrize("words,offered", [
    ("I'm holding with 60, 63 and the Rescue. The balance back in service.", ["E61"]),
    ("Holding the engine for overhaul. All other units can return.", ["R40"]),
])
def test_a_kind_held_is_asked(rig, words, offered):
    iid = call(rig, ("E58", "E60", "E61", "E63", "R40"))
    back(rig, 200, words=words, said=words)
    assert release(rig, iid)["units"] == offered and len(on_call(rig, iid)) == 5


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


@pytest.mark.parametrize("words,said", [
    (ASKS, "60 Control to Sampleville command, all other units are going to service."),
    ("Sampleville FD, all other units can go back in service.", BACK),
    (ASKS, "Sampleville Fire Department, all units back in service."),
])
def test_another_command_or_department_named_is_nothing(rig, words, said):
    iid = call(rig)
    back(rig, 200, words=words, said=said)
    nothing(rig, iid)


@pytest.mark.parametrize("said", ["60 Control to Port Chester command, all units back in service.",
                                  "Incident command, all units back in service."])
def test_our_own_command_named(rig, said):
    iid = call(rig)
    back(rig, 200, said=said)
    assert on_call(rig, iid) == ["E58"]


def test_only_the_calls_address_heard_is_asked(rig):
    """The radio log has the line on the call for the street alone: no tie to who spoke."""
    iid = call(rig)
    ctl(rig, 1, 200, f"{rig.cad.store.incident(iid)['address']}. All units back in service.")
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)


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


@pytest.mark.parametrize("text", ["Engine 62, disregard.", "Correction, the time is 1412."])
def test_a_correction_about_something_else_is_ignored(rig, text):
    iid = call(rig)
    back(rig, 200)
    ctl(rig, 3, 230, text)
    assert on_call(rig, iid) == ["E58"]


def test_what_a_correction_put_back_can_be_released_again(rig):
    iid = call(rig)
    back(rig, 200)
    ctl(rig, 3, 230, "Correction, disregard.")
    assert on_call(rig, iid) == sorted(UNITS)
    back(rig, 290, n=4)                                    # (within the time a question isn't put again, too)
    assert on_call(rig, iid) == ["E58"]


def test_what_a_person_put_back_stays(rig):
    iid = call(rig)
    back(rig, 200)
    undo(rig, iid, steps(rig, iid, "status", "E61")[-1])
    back(rig, 400, n=4)
    assert "E61" in on_call(rig, iid)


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
    assert sorted(s["unit"] for s in steps(rig, iid, "status") if s["status"] == "AQ") == ["E60", "E61", "E62", "E63"]
    undo(rig, iid, steps(rig, iid, "status", "E63")[-1])
    assert on_call(rig, iid) == ["E14", "E63", "E64"]


# -- an order to come on ----------------------------------------------------------------------------------------------

ORDERS = ["Have the rescue continue in.", "Rescue can proceed to the scene.", "Rescue continue in.",
          "Engine 58 to 60 Control, have the ladder continue in.", "Have the aerial continue in.",
          "FAST team, proceed in.", "Car 2 keep coming.", "70 continue in."]


@pytest.mark.parametrize("control_says", [True, False])
@pytest.mark.parametrize("when", [180, 204])                # before the words, and before 60 Control's repeat
@pytest.mark.parametrize("words", ORDERS)
def test_an_order_for_who_we_cannot_tell_is_asked(rig, words, when, control_says):
    iid = call(rig)
    say = (lambda n: ctl(rig, n, when, words)) if control_says else (lambda n: line(rig, n, when, words, rig_="E58"))
    if when < 200:
        say(1)
    line(rig, 2, 200, ASKS, rig_="E58")
    if when > 200:
        say(3)
    ctl(rig, 4, 208, BACK)
    assert on_call(rig, iid) == sorted(UNITS)
    p = release(rig, iid)
    assert p is None or "R40" not in p["units"] or "rescue" not in words.lower()


@pytest.mark.parametrize("words", ["All other units can go back in service. 61 continue in.",
                                   "All other units can go back in service. Sixty one continue in.",
                                   "All units can return. Engine 61 to the scene."])
def test_the_unit_ordered_on_stays(rig, words):
    iid = call(rig)
    back(rig, 200, words=words, said=words)
    assert on_call(rig, iid) == ["E58", "E61"]


@pytest.mark.parametrize("words,stays", [("Rescue 40, continue in.", "R40"), ("Engine 61, continue in.", "E61"),
                                         ("Have Engine 61 continue in.", "E61"), ("Hold Engine 60.", "E60"),
                                         ("Engine 60 hold, you're needed.", "E60")])
def test_ordered_on_just_after_goes_back(rig, words, stays):
    iid = call(rig)
    back(rig, 200)
    assert on_call(rig, iid) == ["E58"]
    ctl(rig, 3, 230, words)
    assert on_call(rig, iid) == sorted(["E58", stays])
    back(rig, 300, n=4)                                    # no person's word: a later release takes it off again
    assert on_call(rig, iid) == ["E58"]


@pytest.mark.parametrize("who,words", [
    ("", "Engine 5 proceed to Invented Road."), ("9905", "Engine 5 continuing in."),
    ("9903", "Rescue 3 to 60 Control, we are remaining on location."), ("", "60 Control to Greenwich Engine 2, continue in."),
    ("", "60 Control to Greenwich Engine 61, continue in."), ("", "Engine 61 proceed to Invented Road."),
    ("E61", "Engine 61 proceeding back in service."), ("E61", "Engine 61 continuing back in service."),
    ("R40", "Copy, we only need a minute, returning."), ("", "Engine 61, continue in service."),
    ("", "Copy, all units continuing to headquarters."), ("", "All units continue to quarters."),
    ("", "Returning units continue available."), ("", "Harrison units continue in."),
    ("", "Have the rescue continue in."), ("", "61 continue in."), ("E58", "Engine 61, continue in."),
])
def test_what_puts_nobody_back(rig, who, words):
    iid = call(rig)
    back(rig, 200)
    if who:
        line(rig, 3, 230, words, rig_=who)
    else:
        ctl(rig, 3, 230, words)
    assert on_call(rig, iid) == ["E58"]


def test_ordered_on_just_after_leaves_the_question(rig):
    iid = call(rig)
    unsure(rig, 200)
    ctl(rig, 3, 230, "Rescue 40, continue in.")
    assert release(rig, iid)["units"] == ["E60", "E61"]


@pytest.mark.parametrize("words", ["Engine 58 continuing to ventilate.", "Engine 58 will continue overhauling.",
                                   "Engine 58, the alarm is reset, we'll continue investigating."])
def test_going_on_with_the_work_is_no_order(rig, words):
    iid = call(rig)
    line(rig, 1, 180, words, rig_="E58")
    back(rig, 200, n=2)
    assert on_call(rig, iid) == ["E58"]


@pytest.mark.parametrize("gap,tied", [(False, True), (True, False)])
def test_a_turns_link_ties_only_next_to_the_units_turn(rig, gap, tied):
    iid = call(rig)
    for turn, tid, unit, disp in ((0, "u", "E61", 0), (2 if gap else 1, "d", "", 1)):
        rig.radio(f"307-{turn}-call_9-t{turn}", T0 + 200 + turn, "", unit=unit)
        rig.cad.store.db.execute("UPDATE radio_traffic SET call_id = 'call_9', turn = ?, dispatcher = ? WHERE id = ?",
                                 (turn, disp, f"307-{turn}-call_9-t{turn}"))
    a, b = "307-0-call_9-t0", f"307-{2 if gap else 1}-call_9-t{2 if gap else 1}"
    for tid, why in ((a, "unit"), (b, "dispatcher")):
        rig.cad.store.db.execute("INSERT OR REPLACE INTO radio_links (traffic_id, incident_id, why, unit) VALUES "
                                 "(?, ?, ?, 'E61')", (tid, iid, why))
    assert (iid in rig.cad.auto.group._linked(b)) == tied


def test_a_unit_from_a_folded_card_goes_back_on_the_kept_one(rig):
    old = call(rig, on_scene="")
    back(rig, 200)
    rig.at(230)
    rig.county(eid="B1", location="88 Invented Avenue", units=("E62",), kind="ALARM/COMM")
    kept = rig.iid("B1")
    rig.at(232)
    rig.change_("B1", units=("E58", "E62"), aliases=("A1",))
    assert rig.cad.store.incident(old)["status"] == "closed"
    assert "E61" not in on_call(rig, kept)
    line(rig, 3, 240, "Engine 61 responding.", rig_="E61")
    assert "E61" in on_call(rig, kept)


# -- towns between, and "on service" ----------------------------------------------------------------------------------

TOWNS = town_names(load())
BOTH = "All Port Chester Rye Brook units go on service."
HEARD = f"Okay, all Port Chester Rye Brook units go on service. {BOTH[:-1]} at seventeen hundred."


@pytest.mark.parametrize("outcome,text", [
    ("go", HEARD), ("go", BOTH), ("go", "All units go on service at 1708."), ("go", "All units going on service."),
    ("go", "All other units going back on service at seventeen hundred."), ("go", "All units back on service."),
    ("go", "All Port Chester units in service."), ("go", "Remaining Rye Brook units can return at 1708."),
    ("go", "All Harrison and Rye Brook units go in service."),
    ("ask", "All units go on service for lunch."), ("ask", "All Rye Brook units go on service, have the rescue continue."),
    ("no", "All Harrison units go on service."), ("no", "All Rye units go back in service."),
    ("no", "All Town of Mamaroneck units go on service."), ("no", "All Rye Brook units go on service, stand by."),
    ("no", "Can all Port Chester units go on service?"), (None, "All units on scene."), (None, "All units on the air."),
    (None, "All units go on scene."),
])
def test_towns_and_on_service(outcome, text):
    assert read(text, P, TOWNS)[0] == outcome


@pytest.mark.parametrize("answer", [HEARD, "Okay, all units go on service at 1708."])
def test_said_on_service_by_60_control_goes_by_itself(rig, answer):
    iid = call(rig)
    line(rig, 1, 200, "Engine 58 to 60 control. Alarm has been reset and holding. All units go back in service.",
         rig_="E58")
    ctl(rig, 2, 208, answer)
    assert on_call(rig, iid) == ["E58"] and release(rig, iid) is None


@pytest.mark.parametrize("words,left", [("All Port Chester units go on service.", ["E14", "E58"]),
                                        ("All Rye Brook units go on service.", ["E58", "E60"]),
                                        (BOTH, ["E58"]), ("All Harrison units go on service.", ["E14", "E58", "E60"])])
def test_only_the_towns_named(rig, words, left):
    iid = call(rig, ("E58", "E60", "E14"))
    back(rig, 200, said=words)
    assert on_call(rig, iid) == left and release(rig, iid) is None


def test_the_lines_disagreeing_on_the_town_take_only_what_both_say(rig):
    iid = call(rig, ("E58", "E60", "E14"))
    back(rig, 200, words="All Rye Brook units go back in service.", said="All Port Chester units go on service.")
    assert on_call(rig, iid) == ["E14", "E58", "E60"]


def test_a_town_told_to_remain_just_before_limits_nothing(rig):
    iid = call(rig, ("E58", "E60", "E14"))
    line(rig, 1, 180, "All Rye Brook units remain.", rig_="E58")
    back(rig, 200, n=2)
    assert on_call(rig, iid) == ["E14", "E58", "E60"] and release(rig, iid)


@pytest.mark.parametrize("rye", ["Rye Brook", "Ry Brook", "Rybrook", "Ryebrook", "Rye-Brook"])
@pytest.mark.parametrize("port", ["Port Chester", "Portchester", "Porchester", "Por Chester", "Fort Chester",
                                  "Fortchester", "Forchester", "Port-Chester"])
def test_our_towns_misheard(rye, port):
    line_ = f"Okay, all {rye} {port} units go on service. All {rye} {port} units go on service at seventeen hundred."
    assert read(line_, P, TOWNS)[0] == "go" and f"{rye} {port}" in read(line_, P, TOWNS)[1]
    assert kept(line_, P, TOWNS) == {"only:port chester", "only:rye brook"}
    assert read(f"All {port} units in service.", P, TOWNS)[0] == "go"
    assert kept(f"The balance of {port} can return.", P, TOWNS) == {"only:port chester"}


def test_a_misheard_town_of_ours_on_a_call(rig):
    iid = call(rig, ("E58", "E60", "E14"))
    back(rig, 200, said="All Rybrook units go on service.")
    assert on_call(rig, iid) == ["E58", "E60"]
