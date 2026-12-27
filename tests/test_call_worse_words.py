"""The words that make an open call worse (sizeup/cad/worse.py), as 60 Control says them: a table of pages that must
sound and pages that must not, each also with no punctuation and with every comma and period moved one word either way
(speech-to-text puts them where it likes). Invented places and sentences only."""
from __future__ import annotations

import re

import pytest

from sizeup.cad import worse

CALL = {"address": "12 Example Ave", "address_raw": "12 EXAMPLE AVE", "place": "Sample Mall"}
AT = "12 Example Avenue"

SOUNDS = [
    # fire
    "Engine 60, respond to a working fire.",
    "Engine 60, respond to a working structure fire.",
    "Respond to a structure fire, all units.",
    "A reported structure fire, Engine 60 respond.",
    "A possible structure fire, respond.",
    "Reported house fire, smoke in the area.",
    "Building fire, callers on the line.",
    "Apartment fire on the second floor.",
    "Commercial fire, heavy smoke.",
    "Kitchen fire, occupants out.",
    "Garage fire, extending to the house.",
    "Fire in the building, respond.",
    "The house is fully involved.",
    "Caller reports fire showing.",
    "We have flames showing from the roof.",
    "Working fire showing out the front window.",
    "Working fire out the rear.",
    "Fire showing out the second floor window.",
    "We have a 10 75, all units respond.",
    "No injuries reported, working fire.",
    "Not sure of the address, working fire.",
    "No hydrant on the block, we have a structure fire.",
    "Occupants not out, house fire.",
    "Not a drill, working fire.",
    "No smoke, but a working fire.",
    "Negative on the gas, we have a structure fire.",
    "Cancel the ambulance, working fire.",
    "House fire, the dog is out.",
    "Kitchen fire, everyone is out of the house.",
    "Commercial fire, heavy smoke, sprinklers holding it in check.",
    "Structure fire. Alarm company also reporting.",
    "Working fire. Sprinkler system activation.",
    "Fire showing. Alarm activation.",
    "Fire in the building. Alarm sounding.",
    "The building is fully involved. Burglar alarm also.",
    "Structure fire, police on scene.",
    "Working fire, mutual aid requested.",
    f"Working structure fire at {AT}, FAST team to the scene.",
    f"Working structure fire at {AT}, relocate Engine 14 to headquarters.",
    f"Stand by for a structure fire at {AT}.",
    f"All members report to quarters, house fire at {AT}.",
    "Relocate to headquarters, we have a working fire at Sample Mall.",
    "Working fire at the Training Center.",
    # alarm level
    "Transmit a second alarm.",
    "Give me a second alarm.",
    "This is now a second alarm.",
    "Going to a second alarm.",
    "Second alarm assignment, respond.",
    "A second alarm, all units.",
    "The 2nd alarm has been transmitted.",
    "Strike a third alarm.",
    "A 2nd alarm structure fire, Ladder 31 respond.",
    "Requesting a second alarm second alarm.",
    "Transmitting second alarm for Rye Brook.",
    "Working fire working fire.",
    "Reporting a structured fire.",
    "Caller reports a house on fire.",
    "Her kitchen is on fire.",
    "The garage is on fire.",
    "The building is on fire.",
    "An apartment on fire.",
    "Fire coming from the roof.",
    "Smoke and fire coming from a window.",
    "Flames coming from the chimney area of the house.",
    "Heavy fire out the back of the house.",
    "Heavy fire on the second floor.",
    "There is fire in the basement.",
    "Fire in the attic.",
    "Fire in the kitchen.",
    "Fire in the walls.",
    "An attic fire.",
    "A basement fire.",
    "Chimney fire extending into the house.",
    "Chimney fire, it has spread to the structure.",
    "A brush fire that spread to a house.",
    "A car fire extending into the garage.",
    "The caller confirms a leak of natural gas.",
    "A confirmed gas leak.",
    "Working fire, all other units stand by.",
    "Working fire, EMS to stand by.",
    "Structure fire, Rescue 40 stand by as the FAST team.",
    # breathing
    "A male not breathing.",
    "A female possibly not breathing.",
    "An infant reportedly not breathing.",
    "Man not moving, not breathing.",
    "Patient not conscious and not breathing.",
    "Subject has no pulse, not breathing.",
    "A person who stopped breathing.",
    "Cardiac arrest, respond.",
    "CPR in progress.",
    "CPR instructions being given.",
    "Is the patient breathing, no, not breathing.",
    # gas, explosion
    "A gas leak from the stove.",
    "Confirmed gas leak in the basement.",
    "A transformer explosion.",
    "Reports of an explosion in the building.",
    "No fire, but a gas leak.",
    # trapped
    "Motor vehicle accident with entrapment.",
    "Rollover with extrication.",
    "A party trapped in the vehicle.",
    "A worker trapped in machinery.",
    "A man fell and is trapped.",
    "A person trapped in the fire.",
    "Person trapped in a trench collapse.",
    "A kayaker trapped in the water.",
    "Car accident, driver pinned.",
    "Accident, no injuries reported, one trapped.",
    "An accident, possible one party trapped.",
    "Car accident, possible entrapment.",
    "Is he breathing, no. CPR in progress.",
    "Is she awake, no. CPR being performed.",
    "Is the patient breathing, no. CPR being administered.",
    "Is he conscious, no, doing CPR.",
    "Are they breathing, no, performing CPR.",
]

SILENT = [
    # alarms and devices
    "Engine 60, respond to a commercial fire alarm.",
    "A commercial fire. Alarm activation.",
    "Commercial fire. Sprinkler system activation.",
    "Kitchen fire. Suppression system went off.",
    "Building fire. Protection system alarm.",
    "Commercial fire and burglar alarm.",
    "Commercial fire and security alarm.",
    "Commercial fire, pull station activated.",
    "A commercial fire sprinkler system activation.",
    "Building fire protection system alarm.",
    "Commercial fire, sprinklers holding it in check.",
    "The building fire panel is showing trouble.",
    "An apartment fire door left open.",
    "A smoke detector activation.",
    "A carbon monoxide detector sounding.",
    "A water flow alarm in the basement.",
    "House fire. Alarm company reports a zone in trouble.",
    "Garage fire. Detector activation.",
    "Apartment fire. Pull station activation.",
    # negated
    "There is no fire.",
    "No, fire showing.",
    "No fire showing.",
    "Not a structure fire.",
    "This is not a working fire.",
    "No longer a working fire.",
    "Check for a structure fire.",
    "No evidence of a structure fire.",
    "No sign of any house fire.",
    "No visible fire showing.",
    "Not going to be a working fire.",
    "No smoke or fire showing.",
    "False report of a structure fire.",
    "Nobody trapped.",
    "No one is trapped.",
    "No persons trapped in the vehicle.",
    "Negative entrapment at this accident.",
    "No CPR needed.",
    "No CPR.",
    "CPR not needed.",
    "CPR is not in progress.",
    "Use CPR precautions.",
    # over
    "The kitchen fire is out.",
    "The house fire's out.",
    "Structure fire out.",
    "Working fire knocked down.",
    "House fire under control.",
    "The building fire is now out.",
    "A house fire extinguished on arrival.",
    "The structure fire was unfounded.",
    "The second alarm is cancelled.",
    "Cancel the second alarm.",
    # another call, a place, a practice
    "Stand by at your headquarters, units operating at a structure fire.",
    "Stand by in your quarters for a working fire.",
    "Respond to headquarters and stand by, units are at a structure fire.",
    "Relocate to headquarters while units are operating at a house fire.",
    "All members report to quarters, stand by during the building fire.",
    "Engine 14, relocate to headquarters. Units operating at a second alarm.",
    "All members report to headquarters, working structure fire.",
    "Engine 14, relocate to Mount Vernon station 3, units operating at a working structure fire.",
    "Stand by in your quarters, a person trapped in a vehicle elsewhere.",
    "This is a drill, working structure fire.",
    "A test page, structure fire.",
    "Respond to 12 Explosion Lane.",
    "Respond to a lift assist on Blast Sample Road.",
    "1075 Sample Street for a water leak.",
    # not a statement of level, not people
    "The second alarm for this location today.",
    "A second alarm company is on the way.",
    "This is the second alarm of the night.",
    "A second alarm from the same building.",
    "A person trapped in the elevator.",
    "A child locked in, trapped behind a door.",
    "A cat trapped in a vehicle.",
    "Reports of people trapped.",
    "A possible gas leak.",
    "A possible underground transformer explosion.",
    "An odor of gas.",
    "A gas leak detector sounding.",
    "A patient with difficulty breathing.",
    "A brush fire.",
    "A commercial fire a larm activation.",
    "Commercial fire trouble signal.",
    "Commercial fire zone 3 activation.",
    "Building fire supervisory signal.",
    "House fire panel.",
    "The kitchen fire was put out by the occupant.",
    "The fire has been put out.",
    "The house fire has been extinguished.",
    "Kitchen fire, food on the stove, out on arrival.",
    "Food on the stove, out on arrival.",
    "A car fire.",
    "A vehicle fire in the driveway.",
    "A trash fire behind the building.",
    "A brush fire near the house.",
    "Fire coming from a car.",
    "The car is on fire.",
    "Heavy fire department presence on the scene.",
    "A chimney fire.",
    "A possible leak of natural gas.",
    "A car is fully involved.",
    "Fire showing from a dumpster.",
    "A vehicle fire on the highway.",
    "Reported structure collapse.",
    "Members signing up for a CPR class.",
]


def heard(text: str) -> dict:
    """What a page's words would add to an open call (on_page's rule)."""
    return {} if worse.elsewhere(text, CALL) else worse.word_steps(text, "INVEST", "CO-NO")


def moved(text: str, by: int) -> str:
    """Every comma and period inside the sentence one word later (by 1) or earlier (by -1)."""
    words = text.split()
    marks = [(i, w[-1]) for i, w in enumerate(words[:-1]) if w[-1] in ",."]
    words = [w[:-1] if i in dict(marks) else w for i, w in enumerate(words)]
    for i, mark in marks:
        j = min(max(i + by, 0), len(words) - 1)
        words[j] = words[j].rstrip(",.") + mark
    return " ".join(words)


def variants(text: str) -> dict[str, str]:
    bare = re.sub(r"[.,](?= |$)", "", text)
    return {"as said": text, "no punctuation": bare, "moved later": moved(text, 1), "moved earlier": moved(text, -1)}


# people trapped, when the call itself says what traps them (no cause in the page)
TRAPPED = ["Reports of people trapped.", "Party trapped.", "Possible one party trapped.", "Occupants trapped."]


@pytest.mark.parametrize("typ,sub,counts", [
    ("STRU", "", True), ("MVF", "", True), ("MVA", "", True), ("BRUSH", "", True), ("RESCUE", "", True),
    ("RESCUE", "WATER", True), ("RESCUE", "STRUCTURAL", True), ("RESCUE", "ELEVATOR", False), ("SERVICE", "LIFT", False),
    ("SERVICE", "LOCKOUT", False), ("RESCUE", "LOCK-IN", False), ("INVEST", "CO-NO", False), ("ALARM", "COMM", False),
])
@pytest.mark.parametrize("text", TRAPPED)
def test_trapped_by_the_calls_type(text, typ, sub, counts):
    for how, said in variants(text).items():
        assert ("trapped" in worse.word_steps(said, typ, sub)) is counts, (how, said)


@pytest.mark.parametrize("text", ["A car accident, party trapped.", "Fire showing, occupants trapped."])
def test_never_trapped_on_an_elevator_or_lock_call(text):
    for typ, sub in (("RESCUE", "ELEVATOR"), ("SERVICE", "LOCKOUT")):
        assert "trapped" not in worse.word_steps(text, typ, sub)


def test_the_table_is_large_and_balanced():
    assert len(SOUNDS) >= 75 and len(SILENT) >= 75


@pytest.mark.parametrize("how", ["as said", "no punctuation", "moved later", "moved earlier"])
def test_the_table(how):
    quiet = [s for s in SOUNDS if not heard(variants(s)[how])]
    loud = [s for s in SILENT if heard(variants(s)[how])]
    assert (quiet, loud) == ([], [])
