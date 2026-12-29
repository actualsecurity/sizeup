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


# -- the words ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    BACK, ASKS, "The remaining units are going to service 1412.", "All other units can go back in service.",
    "Everybody else can return.", "Everyone else can go back.", "Other units 10-8.", "Other units in service.",
    "All others back in service.", "Remaining units, you can return to quarters.", "Return all other units.",
    "The rest of the units can go back in service.", "All remaining companies returning, 14:12.",
    "Engine 61 will handle, all others back in service.", "60 Control copies, all other units are going to quarters.",
    "Command says all other units can go back in service.",
    "We're going to wait here. You can have all the units go back in service.",
    "Negative readings, 614 is going to wait utility. The remaining units are going to service 1412.",
    "All units can go back in service, we'll handle.",
])
def test_words_heard(text):
    assert group_words(text, P)


@pytest.mark.parametrize("text", [
    "Can the remaining units go back in service?", "Can the remaining units go back in service",
    "Should all other units go back", "All other units, are you back in service?", "All other units stand by.",
    "All other units stand by to go back in service.", "Remaining units, not yet.",
    "All other units back in service, not yet.", "All other units are not going back in service.",
    "No other units in service.", "Once Engine 61 is on scene all other units can return.",
    "All other units can return once Engine 61 is on scene.", "When we're done all other units can return.",
    "All other units return to the scene.", "All other units return to 12 Sample Road.",
    "All other units can go back in service except the ladder.", "Hold all other units.",
    "All other units back in service. We still need the ladder.", "All units back in service.",
    "All units can go back in service.", "All other units respond.", "All other units be advised, road closed.",
    "All other units are available to respond.", "Mayday, all other units back.", "Remaining units.",
    "Engine 61 back in service.", "Have all other units returned to service", "Did all other units return",
    "Are the remaining units going to service", "All other units available.", "All other units get back.",
    "We're holding all other units in service.", "Engine 61 on scene, all units in service.",
    "All other units back in service in 10 minutes.", "All other units in service area.",
    "Port Chester, all other units, 10 Sample Road for a fire alarm.",
])
def test_words_that_send_nobody_back(text):
    assert not group_words(text, P)


# -- 60 Control's own line ------------------------------------------------------------------------------------------


def test_the_units_still_on_their_way_come_off(rig):
    iid = call(rig)
    rig.at(100)
    by_hand(rig, "R40", "RS")                             # a person's, but long before the words
    rig.at(180)
    by_hand(rig, "E60", "RS")                             # a person's just before them
    ctl(rig, 1, 200, BACK)
    assert on_call(rig, iid) == ["E58", "E60"]           # on location stays
    assert rig.status("E61") == "AV" and rig.status("R40") == "AV"
    s = steps(rig, iid, "status", "E61")[-1]
    assert s["source"] == "radio" and BACK in s["text"]
    assert any(e["text"].startswith("All other units back (60 Control") and e["text"].endswith("E61, R40 released")
               for e in rig.cad.full(iid)["events"])
    undo(rig, iid, s)
    assert "E61" in on_call(rig, iid) and rig.status("E61") == "DP"
    ctl(rig, 2, 230, BACK)                                # an undone release: never again
    assert "E61" in on_call(rig, iid)


def test_staging_and_named_units_stay(rig):
    iid = call(rig)
    by_hand(rig, "E60", rig.cad.auto._code("staging"))
    ctl(rig, 1, 200, "Engine 61 will handle, all others back in service.")
    assert on_call(rig, iid) == ["E58", "E60", "E61"]


@pytest.mark.parametrize("text", ["Can the remaining units go back in service?", "Remaining units stand by.",
                                  "All units back in service."])
def test_60_control_asking_or_holding_frees_nobody(rig, text):
    iid = call(rig)
    ctl(rig, 1, 200, text)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


def test_nobody_known_to_be_staying_is_asked(rig):
    iid = call(rig, on_scene="")
    ctl(rig, 1, 200, BACK)
    p = release(rig, iid)
    assert on_call(rig, iid) == sorted(UNITS) and p["units"] == ["E58", "E60", "E61", "R40"]
    assert p["text"] == "All other units back: release E58, E60, E61, R40?"
    out = rig.cad.ma_return(iid, {"step": p["id"], "release": True, **WHO})
    assert out["released"] == p["units"] and on_call(rig, iid) == [] and release(rig, iid) is None


def test_a_dismissed_question_releases_nobody(rig):
    iid = call(rig, on_scene="")
    ctl(rig, 1, 200, BACK)
    ctl(rig, 2, 230, BACK)                                # said twice: one question
    assert len(steps(rig, iid, "release?")) == 1
    rig.cad.ma_return(iid, {"step": release(rig, iid)["id"], "release": False, **WHO})
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


def test_said_twice_and_after_acknowledgements_and_the_countys_close(rig):
    iid = call(rig)
    ctl(rig, 1, 200, BACK)
    n = len(steps(rig, iid))
    ctl(rig, 2, 215, BACK)
    line(rig, 3, 220, "Engine 61 received back in service", rig_="E61")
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
    ctl(rig, 1, 200, BACK)
    assert on_call(rig, iid) == ["E60"]                    # (E60 signing on took the placeholder off)
    undo(rig, iid, steps(rig, iid, "status", "E61")[-1])
    assert "E61" in on_call(rig, iid)


# -- a unit says it, 60 Control confirms -----------------------------------------------------------------------------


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


@pytest.mark.parametrize("answer", ["Engine 60, copy.", "Copy.", "Engine 61, stand by.", "Engine 61, negative.",
                                    "Engine 61, copy, not yet.", "Engine 61, say again?"])
def test_not_a_confirmation(rig, answer):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E61")
    ctl(rig, 2, 210, answer)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


def test_a_confirmation_too_late_or_after_a_hold_does_nothing(rig):
    iid = call(rig)
    line(rig, 1, 200, ASKS, rig_="E61")
    ctl(rig, 2, 270, "Engine 61, copy.")
    line(rig, 3, 400, ASKS, rig_="E61")
    line(rig, 4, 405, "Disregard.", rig_="E58")
    ctl(rig, 5, 410, "Engine 61, copy.")
    assert on_call(rig, iid) == sorted(UNITS)


def test_the_confirmation_read_before_the_units_words(rig):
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
    ctl(rig, 2, 210, BACK)
    assert on_call(rig, iid) == ["E58"]
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ? WHERE id = '307-1-call_1-t0'", (ASKS,))
    rig.cad._on_text("307-1-call_1-t0")
    assert on_call(rig, iid) == ["E58", "E61"] and rig.status("E61") == "DP"


def test_words_from_a_radio_nobody_knows_are_asked(rig):
    iid = call(rig)
    line(rig, 1, 200, ASKS)
    ctl(rig, 2, 208, BACK)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)["units"] == ["E60", "E61", "R40"]


def test_a_unit_needed_just_before_stays(rig):
    iid = call(rig)
    line(rig, 1, 180, "Have Engine 60 stay with us.", rig_="E58")
    ctl(rig, 2, 200, BACK)
    assert on_call(rig, iid) == ["E58", "E60"]


def test_something_needed_just_before_is_asked(rig):
    iid = call(rig)
    line(rig, 1, 180, "We still need the ladder.", rig_="E58")
    ctl(rig, 2, 200, BACK)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)


# -- after it -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,status", [("Engine 61 responding.", "RS"), ("Engine 61 on location.", "OL")])
def test_a_unit_that_says_it_again_goes_back_on(rig, text, status):
    iid = call(rig)
    ctl(rig, 1, 200, BACK)
    assert "E61" not in on_call(rig, iid)
    line(rig, 2, 230, text, rig_="E61")
    assert "E61" in on_call(rig, iid) and rig.status("E61") == status
    ctl(rig, 3, 240, BACK)
    assert "E61" in on_call(rig, iid)


def test_one_that_said_it_after_the_words_is_never_taken_off(rig):
    iid = call(rig)
    rig.at(200)
    rig.radio("307-1-call_1-t0", T0 + 200, "", unit="60 CTRL")
    line(rig, 2, 215, "Engine 61 responding.", rig_="E61")
    rig.cad.store.db.execute("UPDATE radio_traffic SET text = ?, dispatcher = 1 WHERE id = '307-1-call_1-t0'", (BACK,))
    rig.cad._on_text("307-1-call_1-t0")
    assert on_call(rig, iid) == ["E58", "E61"]


# -- which call -----------------------------------------------------------------------------------------------------


def test_two_open_calls_are_asked_never_guessed(rig):
    a, b = two_calls(rig)
    ctl(rig, 1, 200, BACK)
    assert on_call(rig, a) == sorted(UNITS) and on_call(rig, b) == ["E62", "E63"]
    pa, pb = release(rig, a), release(rig, b)
    assert pa["units"] == ["E60", "E61", "R40"] and pb["units"] == ["E62", "E63"]
    rig.cad.ma_return(a, {"step": pa["id"], "release": True, **WHO})
    assert on_call(rig, a) == ["E58"] and release(rig, b) is None and on_call(rig, b) == ["E62", "E63"]


def test_a_named_unit_says_which_of_two_calls(rig):
    a, b = two_calls(rig)
    ctl(rig, 1, 200, "Engine 58 will handle, all others back in service.")
    assert on_call(rig, a) == ["E58"] and on_call(rig, b) == ["E62", "E63"] and release(rig, b) is None


def test_the_calls_own_channel_says_which(rig):
    a, b = two_calls(rig)
    rig.cad.opchan.assign(a, TG31, "manual", T0 + 110, operator="Lt. Test")
    ctl(rig, 1, 200, BACK, tg=TG31)
    assert on_call(rig, a) == ["E58"] and on_call(rig, b) == ["E62", "E63"] and release(rig, b) is None


def test_on_our_channel_while_the_call_is_worked_elsewhere_is_asked(rig):
    iid = call(rig)
    rig.cad.opchan.assign(iid, TG31, "manual", T0 + 70, operator="Lt. Test")
    ctl(rig, 1, 200, BACK)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid)


def test_another_calls_unit_saying_it_frees_nobody_here(rig):
    a, b = two_calls(rig)
    by_hand(rig, "E62", "OL")
    line(rig, 1, 200, ASKS, rig_="E62")
    ctl(rig, 2, 208, ASKS)
    assert on_call(rig, a) == sorted(UNITS) and release(rig, a) is None and on_call(rig, b) == ["E62"]


def test_just_after_another_call_closed_is_asked(rig):
    a, b = two_calls(rig)
    rig.at(150)
    rig.cad.close(b, {"disposition": "COMPLETE", **WHO})
    ctl(rig, 1, 200, BACK)
    assert on_call(rig, a) == sorted(UNITS) and release(rig, a)


def test_nothing_while_pcfd_is_dispatching(rig):
    iid = call(rig)
    rig.cad.auto.set_mode("pcfd", "Lt. Test")
    ctl(rig, 1, 200, BACK)
    assert on_call(rig, iid) == sorted(UNITS) and release(rig, iid) is None


# -- the whole of it ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("restarts", [False, True])
def test_the_whole_call(rig, restarts):
    """The engine at the scene never heard on location sends the others back, 60 Control repeats it with a number
    misheard, three acknowledge (two as numbers alone)."""
    again = (lambda: restart(rig)) if restarts else (lambda: None)
    iid = call(rig, ("E58", "E60", "E61", "E62", "E63", "E64"), on_scene="E64")
    again()
    line(rig, 1, 600, "We have no readings in the house. We're going to wait here for the gas company. "
                      "You can have all the units go back in service.", rig_="E58")
    assert len(on_call(rig, iid)) == 6
    again()
    ctl(rig, 2, 608, "Negative readings, 614 is going to wait utility. The remaining units are going to service 1412.")
    assert on_call(rig, iid) == ["E58", "E64"] and rig.status("E58") == "DP" and rig.status("E64") == "OL"
    again()
    line(rig, 3, 620, "Engine 60 received back in service", rig_="E60")
    line(rig, 4, 628, "614 in service", rig_="E61")
    line(rig, 5, 636, "62 received", rig_="E62")
    assert on_call(rig, iid) == ["E58", "E64"] and release(rig, iid) is None
    assert sorted(s["unit"] for s in steps(rig, iid, "status") if s["status"] == "AV") == ["E60", "E61", "E62", "E63"]
    undo(rig, iid, steps(rig, iid, "status", "E63")[-1])
    assert on_call(rig, iid) == ["E58", "E63", "E64"]
