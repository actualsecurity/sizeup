"""Airport alerts that build up over several transmissions (GitHub #369): an abnormal go-around heard on HPN ATC, the
aircraft followed through its frequency changes, and "alert level N" declared on 60 Control's fire radio.

The single-transmission rules (sizeup/atc.py, data/atc/rules.json) miss an emergency that is never called one: a go-around,
then "we have a flap fail indication", "we have to run a checklist", "we may go to a different airport", minutes apart and
mostly without a callsign. This watch keeps a short memory per aircraft instead.

    the aircraft    the talker of each airband transmission: the ATC talker record when the app has one
                    (sizeup/atc_talkers.py: the callsign heard, matched to ADS-B, or its exchange's subject), else the
                    callsign heard (sizeup/atc.py attribute), else the LAST aircraft named on the channel (any: an
                    exchange never reaches past another aircraft) when this watch follows it, within EXCHANGE_S
                    (EXCHANGE_ABN_S for one with a go-around or an abnormal phrase already: a pilot's "we have to run a
                    checklist" after the controller called them), else (a go-around or abnormal phrase heard, nothing
                    about the ground in it) the one airborne aircraft whose track just went around. Otherwise it waits
                    ORPHAN_S for the next aircraft named on the channel that can be it: airborne (never one on the
                    ground or departing), and no other aircraft's track went around; ambiguous: it stays unassigned.
                    "Traffic going around" said to another aircraft is not that aircraft's go-around, and a controller's
                    words TO an aircraft about another one ("<callsign>, hold short, emergency aircraft on final", a traffic
                    advisory, "the aircraft ahead has a gear problem", "following a King Air with a hydraulic failure")
                    are not that aircraft's abnormal phrases (aimed_elsewhere; never its own trouble: "mayday", "we've
                    lost ...", "our ...", "request emergency equipment", "your left brake": #353; a pilot's "be advised,
                    hydraulic failure, request ..." is its own: #380)
    go-around       "go around", "going around", "missed approach", "going missed" (GO_AROUND); or the aircraft's own
                    track: arriving in the last ADSB_ARRIVING_S, now near / departing / low and not descending (the
                    Aircraft layer's PhaseMemory, #279: a climb after an approach)
    abnormal        ABNORMAL. Strong (the aircraft is in trouble): flaps, gear, hydraulics, engine, smoke on board (a
                    smoke indication / light / warning too), declaring / an emergency, souls on board, low / minimum
                    fuel. Weak: a checklist being run, divert / "a
                    different airport", fuel remaining, unable to land / extend, a "fail indication", troubleshooting,
                    "some airspace". What a normal flight says never counts: "flaps 20", "gear down", "checklist
                    complete", the before / after takeoff checklist, "divert around the weather", "unable to maintain
                    visual separation", a brush fire's smoke (sizeup/atc.py's). Training ("practice", "low approach")
                    counts for nothing, and neither do weak phrases alone around real weather words (WEATHER: "unable to
                    land with this weather, divert to our alternate"; "our alternate" alone is not weather), nor "single
                    engine taxi" (that phrase only). Mis-hearings are fixed first (fuzzy(): "flat fail" -> flap fail, "flats" ->
                    flaps, "go round"; a go-around cut off at "we have a flat" is a flap problem)
    the pre-alert   ([atc] prealerts "intel", #1070: raised unpushed, and the story is an intel event of the airport pack:
                    its rule air.abnormal on the story's last transmission, the aircraft as followed here; engine.detected)
                    source "atc", kind "abnormal", subject acft:<callsign> (the same one sizeup/atc.py's rules make for the
                    aircraft, so the two never show twice):
                      a go-around (words or track) and a strong phrase, or two kinds, from the aircraft within WINDOW_S
                      one transmission with two strong kinds, or three kinds with one strong
                      two transmissions or more with abnormal phrases (one of them strong) within WINDOW_S
                    A clip that started over STALE_S ago (a re-run, a late delivery) raises nothing (added to an open one);
                    a re-run of a transmission heard before replaces what it said (never stacks on it)
                    confidence: conf(); escalated (added to it, higher) on each further abnormal transmission and when
                    the track confirms the go-around. Every later transmission of the aircraft, on any of our airband
                    channels, is added to it while it is open
    hand-offs       "contact New York approach 120.8" or the pilot's readback ("20.8, <callsign>": the leading 1 dropped)
                    for the aircraft of an open pre-alert: its "Where" line says where it went ("NY App 120.8"), mapped to
                    our airband channels (real channel spacing only: 25 kHz, or an 8.33 kHz name said in full; never an
                    altimeter read back, "29.92"; #260: the channel whose frequency or schedule has it; received now when the
                    schedule has it on then, or an "also" frequency, #275); not ours: "off our channels · tracking by
                    ADS-B". Heard again on the tower ("on the visual 34", "tower, <callsign>"): back on HPN Tower
    kept open       while the aircraft is on ADS-B (tick(), every picture of the Aircraft layer): the pre-alert's details
                    are refreshed, so it doesn't expire while the aircraft is away
    closed          ADS-B: on the ground at HPN (landed); gone from ADS-B LOST_S having been LEAVE_NEAR_NM out or
                    more, or past LEAVE_NM (left the area: a divert); 60 Control: the alert canceled, "landed without
                    incident", "down safely"

60 Control (heard_radio(): every transcript on our fire channels and talkgroups, Cad._on_text, #297's hook):

    declared        "alert level 1/2/3" ("alert 2", "alert level two", "alert II"; misheard "alert level won / to / tree"
                    only with the airport in it) with the airport in it: HPN, the airport, a runway, a final, an aircraft
                    or its type, "declaring"; never with another airport of OTHER_AIRPORTS named and none of ours ("Danbury
                    airport"; ours: [atc] airport_names, "west chester" too: speech-to-text splits it).
                    The type, the problem, the runway and the final distance as heard: "HPN Alert 1 · standby · Citation
                    · flaps · 5 mi final RWY 16". A drill is marked so and never makes an incident. Without the airport
                    in it, only a change of the open alert ("upgrade / go to / now an alert 2", "downgraded to an alert
                    1") or its readback, from the car that declared it or 60 Control ("alert level 2 heat advisory": never)
    attached        to the open pre-alert of the tower for the same aircraft (the only one open with an aircraft, or the
                    only one whose type fits), its title the alert's from then on, and pushed again; else its own
                    (source "radio"). A readback or a repeat is added to the same; a higher level escalates it
    canceled        "alert (level 1) canceled", "landed without incident", "down safely", "on the ground safely", with the
                    open alert's level or the aircraft / airport in it ("the alarm company's alert was canceled", "the
                    patient is down safely": never); a declaration in it is read first ("cancel the alert 1, upgrading
                    to an alert level 2"). Not when it says the opposite, asks, or is still to come ("has not landed
                    safely", "should be down safely in two minutes", "don't cancel the alert"): it stays open. After a
                    cancel, a new declaration is a new alert
    per level       the department: Alert 1 PCFD doesn't respond to but stands by for: a STANDBY pre-alert, never an
                    incident ("HPN Alert 1 · standby · ..."). Alert 2 and 3 PCFD responds to: the pre-alert and a QUEUED
                    Airport incident at the airport (never dispatched), which the county's event or the 60 Control page
                    attaches to when it comes (sizeup/cad/sources.py alert_incident; in 60 Control mode the county's
                    event makes it tracked). [atc] alert_level_incident = [2, 3] (the default) says which levels make one.
                    One incident per call: the county's event or the page that came first is the one (_open_event: an
                    alert one within ALERT_WINDOW_S, an untyped Airport one within SAME_CALL_S, no alert level on it
                    yet), and one that comes after attaches (alert_incident; an alert one dispatched up to 20 min
                    before the declaration, an untyped one 5 min; never one dispatched after 60 Control's cancel).
                    Never two that name different aircraft (a type or a tail both said: other_aircraft, #380).
                    Alert 1 is never an incident: not as a setting, and the county's or the page's "AIRPORT ALERT 1"
                    joins the standby pre-alert (standby(); the county's never pushed); its card says Acknowledge (no event).
                    An upgrade (1 -> 2) escalates the same pre-alert into the incident; a cancel ends a pre-alert and is a
                    line on an incident's timeline (never closes it). An alert with its incident open never expires; one
                    a person accepted takes a later level for the same aircraft (type), or with no type said, a repeat of
                    its level within MATCH_WINDOW_S. The level is kept per transmission (_said): a re-run (re-transcription)
                    replaces its own, so a misheard higher first reading comes back down (an incident it made alone taken
                    back)
    first           both kinds poll the county's feed at once (Sources.poke: the station's sources_poll_now), so its
                    event comes as early as it can; ATC's is a "possible incoming" (the earliest warning, never an
                    incident), 60 Control's the highest (pushed at the top priority, listed first) in either dispatch mode.
                    A level pushed (and polled for) again only above any pushed, or REPUSH_S after (1 -> 2 -> 1 -> 2: once).
                    Not [atc] enabled's: that setting is the airband's (heard_atc, tick)

Never anything outside the CAD of record: the app feeds it there only (App._atc, Cad._on_text, the Aircraft layer's
on_view)."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable, Sequence

from sizeup import atc, atc_scope
from sizeup.cad import airport
from sizeup.cad.airport_alerts import AirportAlert
from sizeup.tz import TZ

WINDOW_S = 10 * 60.0            # a go-around and an abnormal phrase this close together: one story
EXCHANGE_S = 45.0               # a transmission with no callsign this soon after one with: the same aircraft's ...
EXCHANGE_ABN_S = 120.0          # ... this soon for an aircraft already with a go-around or an abnormal phrase
ORPHAN_S = 90.0                 # a go-around / abnormal heard with no callsign: the next aircraft named this soon's
STALE_S = 10 * 60.0             # a clip that started longer ago than this (a re-run, a late delivery) raises nothing
KEEP_S = 30 * 60.0              # an aircraft with no pre-alert forgotten after this long unheard
ADSB_ARRIVING_S = 5 * 60.0      # arriving this recently, now climbing away near HPN: a go-around on the track
ADSB_GA_NM = 10.0
LOST_S = 10 * 60.0              # gone from ADS-B this long ...
LEAVE_NEAR_NM = 10.0            # ... having been this far out: it left the area
LEAVE_NM = 40.0                 # this far out: it left the area (NY Approach's own reach, sizeup/atc_scope.py)
LANDED_NM = 2.0                 # on the ground this close to HPN: landed
LEVEL_KEEP_S = 2 * 3600.0       # an alert level's pre-alert: a readback or a cancel this long after still finds it
INCIDENT_LEVELS = (2, 3)        # the alert levels PCFD responds to (the department): an incident; Alert 1: standby
ATTACH_S = 60 * 60.0            # a tower pre-alert updated this recently can take the alert level
MHZ_TOL = 0.006
RETURN_S = 60.0                 # heard on the tower this long after a hand-off: back (sooner, only with its words)
REPUSH_S = 5 * 60.0             # an alert level pushed (and the feed polled) again: a level above any pushed, or this long after

_FIX = [   # speech-to-text mis-hearings, on atc.normalize() text
    (re.compile(r"\bflat(?=\s+(?:fail|failure|failed|fault|indication|problem|problems|issue|issues|stuck|asymmetry|"
                r"malfunction|warning|light|lever|setting|system|jam|jammed)\b)"), "flap"),
    (re.compile(r"\bflats(?=\s+(?:fail|failure|failed|fault|indication|problem|problems|issue|issues|stuck|are|aren t|didn t|"
                r"won t|wont|will not|not|indication|system)\b)"), "flaps"),
    (re.compile(r"\bflabs?\b"), lambda m: "flaps" if m.group(0).endswith("s") else "flap"),
    (re.compile(r"\bgo(?:ing)? round\b"), lambda m: m.group(0).replace(" round", " around")),
    (re.compile(r"\bgoaround\b"), "go around"),
]

GO_AROUND = re.compile(r"\b(?:go(?:ing)? around|went around|missed approach|going missed|execut\w* (?:the )?missed|"
                       r"balked landing)\b")

# (kind, label, strong, pattern, not): an abnormal phrase. "strong": the aircraft itself is in trouble (a mechanical
# problem, smoke on board, an emergency); the others (a checklist, a divert, fuel remaining, unable, "a problem") say
# little alone: a go-around for the weather and a trip to the alternate is routine (_story).
_ABN = [
    ("flaps", "flaps", True,
     r"flaps? (?:\w+ )?(?:fail|failure|failed|fault|indication|problem|problems|issue|issues|stuck|asymmetry|asymmetric|"
     r"malfunction|warning|jam|jammed|split)|(?:no|zero|partial|without) flaps|flapless|"
     r"flaps? (?:won t|wont|will not|didn t|did not|aren t|are not|not) (?:\w+ )?(?:extend\w*|retract\w*|com\w+|deploy\w*|"
     r"work\w*|mov\w+)", ""),
    ("gear", "gear", True,
     r"(?:landing |nose |main )?gear (?:\w+ )?(?:fail|failure|failed|problem|problems|issue|issues|indication|unsafe|"
     r"malfunction|warning|stuck|disagree)|unsafe gear|gear (?:won t|wont|will not|didn t|did not|not) (?:\w+ )?"
     r"(?:down|up|extend\w*|retract\w*|lock\w*|com\w+)|no (?:gear|nose gear|main gear) (?:indication|light)", ""),
    ("hydraulics", "hydraulics", True,
     r"hydraulics? (?:\w+ )?(?:fail|failure|failed|problem|problems|issue|issues|leak|leaking|pressure|loss|quantity)|"
     r"lost (?:\w+ ){0,2}hydraulics?|no hydraulics?", ""),
    ("engine", "engine", True,
     r"engine (?:\w+ )?(?:fail|failure|failed|out|problem|problems|issue|issues|fire|shut ?down|shutdown|vibration|surge|"
     r"surging|rough|loss|quit|chip)|lost (?:an |the |one |our |number (?:one|two|1|2) )?engine|single engine (?:approach|"
     r"landing)|flame ?out|loss of (?:power|thrust)",
     # ground ops, that phrase only: "number two engine shut down, single engine taxi" ("engine failure" beside it counts)
     r"(?:(?:number \w+ |left |right |one |the |our )?engine (?:is |s )?shut ?down (?:for (?:a |the )?|and |to )?)?"
     r"single engine taxi\w*|shut ?down (?:\w+ ){0,3}?(?:for|to) (?:a |the )?(?:single engine )?taxi\w*"),
    ("smoke", "smoke", True,      # on board: smoke off the field (a brush fire) is sizeup/atc.py's
     r"smoke (?:in|on) (?:the |our )?(?:cockpit|cabin|flight deck|aircraft|airplane|plane|lav\w*|galley)|smoke on ?board|"
     r"(?:we have|we ve got|we got|we re getting|getting) (?:some )?smoke|fumes|burning smell|smell (?:of )?(?:smoke|burning)|"
     r"smoke (?:indication|light|warning|detector|alarm)|"     # "we have a smoke indication" (#380)
     r"(?:engine|apu|brake|brakes|wheel|electrical) fire|fire (?:light|warning|indication|bell)|(?:we re|we are) on fire", ""),
    ("emergency", "emergency", True,
     r"declar\w* (?:an |a )?(?:emergency|mayday)|(?:we have|we re|we are|have) an emergency|emergency (?:aircraft|landing|"
     r"return)|may ?day|pan pan", r"no emergency|not (?:an |declaring )?(?:an )?emergency"),
    ("souls", "souls on board", True, r"souls|soles on board|(?:people|persons) on board", ""),
    ("fuel", "low fuel", True,
     r"fuel (?:emergency|leak|leaking|low|critical|starvation|exhaustion)|minimum fuel|low (?:on )?fuel|leaking fuel",
     r"low (?:on )?fuel (?:at|in|from|leaving) \w+"),
    ("fuel_left", "fuel remaining", False, r"fuel (?:remaining|on board)|(?:hours?|minutes?) of fuel", ""),
    ("checklist", "checklist", False,
     r"(?:run|running|ran|work|working|go through|going through|do|doing|need to|have to|got to|gotta) (?:\w+ ){0,3}"
     r"(?:checklists?|qrh)|qrh|(?:emergency|abnormal|non ?normal) checklists?",
     r"checklists? (?:is |are |s )?(?:complete|completed|done|finished)|(?:before|after) (?:takeoff|take off|landing|start|"
     r"starting|taxi) checklists?|(?:descent|approach|climb|cruise|shutdown|parking) checklists?|checklists? (?:\w+ ){0,4}"
     r"(?:ready|before departure|before we go)"),
    ("divert", "divert", False,
     r"divert\w*|diversion|(?:a |to |the )?different airport|another airport|alternate airport|"
     r"go(?:ing)? to (?:our |the )?alternate|land (?:somewhere )?else",
     r"divert\w* (?:around|from|left|right)|deviat\w*|alternate (?:taxiway|runway|route|frequency)|another airport (?:in the "
     r"area )?reports?|(?:diverting|diverted|came) from|divert\w* (?:\w+ ){0,3}?(?:for|because of|due to) (?:the )?"
     r"(?:weather|wx|visibility|ceilings?|minimums|fog|wind ?shear)"),
    ("unable", "unable", False,
     r"unable (?:to )?(?:land|extend|retract|lower|raise|get (?:the )?(?:gear|flaps?)|hold altitude|control)",
     r"unable (?:to )?land (?:\w+ ){0,4}?(?:weather|wx|visibility|ceilings?|minimums|mins|fog|wind ?shear|crosswind|tailwind|"
     r"conditions)"),
    ("problem", "a problem", False,
     r"(?:fail|failure) indication|(?:we ve|we have|we got|we ve got|got) (?:a |an |some )?(?:problem|indication|"
     r"malfunction)|troubleshoot\w*|(?:some|block of|a block of) airspace|work(?:ing)? (?:the |a |this |our )?"
     r"(?:problem|issue)", r"problem with (?:the |our |my )?(?:clearance|flight plan|route|wind|weather)"),
]
# the weather's plan, not trouble: a miss for the weather and a trip to the alternate (weak phrases alone: quiet, _story).
# Real weather words only: "our alternate" alone is not weather (a problem can send it there too), and neither is the
# wind the tower reads in every clearance ("wind 330 at 8"): only gusts, shear, a crosswind or tailwind
WEATHER = re.compile(r"\b(?:weather|wx|minimums|below mins|visibility|ceilings?|fog|wind ?shear|crosswind|tailwind|gusts?|"
                     r"gusting|(?:no|not) (?:\w+ )?(?:runway|lights|field) (?:in sight|insight)|(?:runway|field|lights) not in sight|"
                     r"(?:couldn t|could not|didn t|did not|can t|cannot) (?:\w+ )?(?:see|get|find) (?:the )?(?:runway|lights|field))\b")
# training, not trouble: an exchange that says so counts for nothing (a practice single-engine approach, a low approach)
PRACTICE = re.compile(r"\b(?:practice|training|low approach|touch and go|the option|simulated|check ?ride)\b")
FLAT_END = re.compile(r"\b(?:have|got|with) (?:a |some )?flats?$")    # "...go around, we have a flat." (cut off)


@dataclass(frozen=True)
class Abn:
    kind: str
    label: str
    strong: bool
    rx: re.Pattern
    never: re.Pattern | None


ABNORMAL = [Abn(k, lab, st, re.compile(rf"(?<![a-z0-9])(?:{p})(?![a-z0-9])"),
                re.compile(rf"(?<![a-z0-9])(?:{n})(?![a-z0-9])") if n else None) for k, lab, st, p, n in _ABN]


def fuzzy(norm: str) -> str:
    """Mis-hearings fixed: "flat fail indication" -> "flap fail indication", "go round" -> "go around"."""
    for rx, rep in _FIX:
        norm = rx.sub(rep, norm)
    return norm


def abnormal(norm: str) -> list[tuple[Abn, str]]:
    """The abnormal phrases in a (normalized, fuzzy()-fixed) transmission: (rule, the words)."""
    out = []
    for a in ABNORMAL:
        if a.never is not None and a.never.search(norm):
            # the words that mean something normal: the rest of the transmission may still count
            rest = a.never.sub(" ", norm)
            m = a.rx.search(rest)
        else:
            m = a.rx.search(norm)
        if m:
            out.append((a, m.group(0)))
    return out


# another aircraft's go-around told to this one ("hold short, traffic going around"): not this one's
OTHERS_GO_AROUND = re.compile(r"\b(?:traffic|aircraft|jet|company|preceding|the (?:\w+ )?(?:ahead|in front)|cessna|citation|"
                              r"(?:a|the) \w+) (?:is |was )?(?:going around|went around|on the go around|on the missed)\b|"
                              r"\bfor (?:the |a )?(?:go around|missed approach)\b")
# a no-callsign transmission from the ground (a leak at the ramp): never an airborne aircraft's by the track alone
GROUND_CUE = re.compile(r"\b(?:taxi\w*|ramp|gate|parking|hold(?:ing)? short|on the ground|fbo|back to the (?:ramp|gate|"
                        r"hangar)|stop(?:ped)? on|blocking)\b")


# A controller's words TO an aircraft about another one (aimed_elsewhere): a traffic advisory or a hold-short to it
# ("hold short, emergency aircraft on final", "traffic for you, an aircraft with a gear problem on final"), or words
# about another aircraft (OTHER_MARK, CRAFT_WITH). A pilot's "traffic permitting" is its own phrase, never one; neither
# is "be advised" (#380: a pilot's "be advised, hydraulic failure, request ..." is its own).
ADVISORY = re.compile(r"\b(?:traffic|caution|hold(?:ing)? short|for you|emergency (?:aircraft|traffic|in progress)|"
                      r"(?:an|the|another) (?:aircraft|airplane|jet) (?:with|declaring|on (?:a )?(?:\w+ )?(?:mile )?final)|"
                      r"(?:equipment|trucks?|crash crew) (?:rolling|on|crossing|responding))\b")
_TYPE = airport._TYPES.pattern.replace("(?P<t>", "(?:")                 # "king air", "citation", "gulfstream g 450" ...
_CRAFT = rf"(?:aircraft|airplane|plane|jet|traffic|helicopter|{_TYPE})"
# words about another aircraft, said outright (#380): "traffic", "the aircraft ahead", "in front of you", "following a
# King Air", "a Citation on a two mile final", "emergency aircraft", "hold short", "the Citation has ...". A pronoun alone
# ("he's", "they're reporting smoke in the cabin": a pilot's own crew) never is
OTHER_MARK = re.compile(rf"\b(?:traffic|in front of you|following (?:a|an|the)|hold(?:ing)? short|"
                        rf"emergency (?:aircraft|traffic|in progress)|"
                        rf"the (?:\w+ )?(?:aircraft|airplane|plane|jet|traffic|{_TYPE}) (?:\w+ )?(?:ahead|in front)|"
                        rf"(?:{_CRAFT}|is) on (?:a )?(?:\w+ )?(?:mile )?final|"     # "... is on a three mile final"
                        rf"the {_CRAFT} (?:has|had|is reporting|reports|reported|declared))\b")
# ... and "a Citation with a gear problem": another aircraft's, unless the pilot asks for something (PILOT_ASKS)
CRAFT_WITH = re.compile(rf"\b(?:a|an|the|another) (?:\w+ )?{_CRAFT} with (?:a|an|some|the|no|low)\b")
# a pilot asking for something ("request the long runway", "we'd like to hold", "unable"): with no other aircraft said
# outright (OTHER_MARK), the trouble in it is its own ("be advised, hydraulic failure, request ..."; "a Citation with a
# gear problem, request ..."); a controller's "request you ..." is not one
PILOT_ASKS = re.compile(r"\b(?:request(?:ing)?(?! you\b)|we ?d like|we would like|we ?ll need|we need|we want|unable)\b")
NOT_ADVISORY = re.compile(r"\btraffic permitting\b")
# Whose trouble it is: an emergency of its own (#353: never silenced), the controller's words about it ("your left
# brake is smoking"), or a first-person trouble phrase next to the abnormal words (own_trouble). A bare "we" is
# nobody's trouble: controllers say "we have traffic for you", "we'll call you".
OWN_EMERGENCY = re.compile(r"\b(?:may ?day|pan pan|(?:we re|we are|we|i m|i am) (?:\w+ )?declar\w*)\b")
YOURS = re.compile(r"\byour (?:\w+ ){0,2}(?:brakes?|engines?|gear|flaps?|wheels?|tires?|hydraulics?|smoke|fire|aircraft|"
                   r"airplane)\b|\byou (?:have|ve got|got|re on|are on) (?:a |an |some )?(?:\w+ )?(?:smoke|fire|fuel|flames?|leak)\b")
# right before the abnormal words: "we've lost (an engine)", "we have a (flap problem)", "we've got (smoke)", "our
# (left engine failed)", "we're getting (smoke)"
OWN_LEAD = re.compile(r"\b(?:we ?ve lost|we have lost|we lost|i ?ve lost|i lost|we ?ve got|we got|i ?ve got|we have|we ve|"
                      r"weve|i have|i ve|ive|we re (?:getting|losing|showing|seeing|having)|we are (?:getting|losing|showing|seeing|"
                      r"having)|our|my)(?: (?:a|an|some|the|no|number \w+|left|right|one|two|main|nose))*\s*$")
OWN_REQUEST = re.compile(r"\brequest(?:ing)? (?:the )?(?:emergency )?(?:equipment|trucks|crash crew|arff|fire trucks)\b")
THIRD = re.compile(r"\b(?:emergency|an emergency) (?:aircraft|traffic|in progress)\b|^(?:aircraft|traffic)\b")


def own_trouble(norm: str, hits: Sequence[tuple]) -> bool:
    """The aircraft's own trouble in its words: "request emergency equipment", or a first-person trouble phrase right
    before (or starting) an abnormal phrase that is not about another aircraft ("emergency aircraft")."""
    if OWN_REQUEST.search(norm):
        return True
    for _a, w in hits:
        i = norm.find(w)
        if i < 0 or THIRD.search(w) or THIRD.match(norm[i + len(w):].strip()):
            continue
        if re.match(r"(?:we|i|our|my)\b", w) or OWN_LEAD.search(norm[:i]):
            return True
    return False


def aimed_elsewhere(norm: str, called_first: bool, plane: dict | None, hits: Sequence[tuple] = ()) -> bool:
    """A controller's words TO the named aircraft whose abnormal phrases are not its own: called first (a controller
    calls the aircraft; a pilot ends with its callsign, or starts with the facility), none of its own trouble in it
    (OWN_EMERGENCY, YOURS, own_trouble), and an advisory in it (ADVISORY: "traffic", "emergency aircraft", "caution",
    "hold short", "for you"; OTHER_MARK: "the aircraft ahead", "following a King Air"; CRAFT_WITH: "a Citation with a
    gear problem"), or the aircraft on the ground on ADS-B. A request ("request the long runway", "we'd like",
    "unable") with no other aircraft said outright (OTHER_MARK) is the pilot's own, "be advised" or not. One rule, whoever says "we": "N123AB, we've lost an engine, request
    emergency equipment" is its own; "N456CD, we have traffic for you, emergency aircraft on final" is not."""
    if not called_first:                                # the aircraft's own transmission, or unknown
        return False
    if OWN_EMERGENCY.search(norm) or YOURS.search(norm) or own_trouble(norm, hits):
        return False
    # (the controller's words about it win over another aircraft's in one sentence: "your brake is smoking, the
    # traffic ahead ..." is its own; YOURS above)
    said = NOT_ADVISORY.sub(" ", norm)
    marked = OTHER_MARK.search(said)
    if PILOT_ASKS.search(said) and not marked:
        return False                                    # "be advised, hydraulic failure, request the long runway"
    return bool(marked or CRAFT_WITH.search(said) or ADVISORY.search(said) or airborne(plane) is False)


def go_around(norm: str) -> str:
    m = GO_AROUND.search(OTHERS_GO_AROUND.sub(" ", norm))
    return m.group(0) if m else ""


def airborne(plane: dict | None, went_around: bool = False) -> bool | None:
    """Whether an aircraft can be the one with the go-around or the problem in the air: on the ground, or departing
    (unless its own track went around), it can't; None: no ADS-B to say."""
    if not plane:
        return None
    if plane.get("alt") == "ground" or plane.get("phase") in ("ground", "other_ground"):
        return False
    if plane.get("phase") == "departing" and not went_around:
        return False
    return True


# -- frequencies ------------------------------------------------------------------------------------------------------

_NUMW = {"zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "tree": 3, "four": 4, "fower": 4, "five": 5, "fife": 5,
         "six": 6, "seven": 7, "eight": 8, "nine": 9, "niner": 9}
_TENSW = {"eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30}
_D = r"(?:\d|zero|oh|one|two|three|tree|four|fower|five|fife|six|seven|eight|nine|niner)"
_WHOLE = (rf"(?P<w>1[123]\d|1[123] \d|one (?:one|two|three) {_D}|(?:twenty|thirty)(?: {_D})?|1[89]|2\d|3[0-6])")
_FRAC = rf"(?P<f>\d{{1,3}}|{_D}(?: {_D}){{0,2}})"
FREQ = re.compile(rf"(?<![a-z0-9])(?:{_WHOLE}) (?:point |decimal |dot )?{_FRAC}(?![a-z0-9])")
_HANDOFF = re.compile(r"\b(?:contact|monitor|switch(?:ing)?(?: to)?|over to|going to|go to|change to|frequency change)\b")
_FACILITY = re.compile(r"\b(?P<f>approach|departure|center|centre|ground|tower|clearance|delivery|app|dep)\b")
_RETURN = re.compile(r"\b(?:on the (?:visual|ils|rnav|localizer|gps|approach)|tower\b|with you|westchester tower)")


# a number said after these words, or before these, is never a frequency ("runway 34, three miles" is not 134.3)
NOT_FREQ_BEFORE = frozenset(("altimeter", "squawk", "heading", "wind", "maintain", "climb", "descend", "runway", "runways",
                             "rwy", "final", "miles", "mile", "speed", "altitude", "level", "number", "turn", "fly", "radial"))
NOT_FREQ_AFTER = frozenset(("mile", "miles", "mi", "dme", "knots", "knot", "kts", "feet", "foot", "ft", "thousand",
                            "hundred", "degrees", "final", "left", "right", "center", "heading", "oclock"))


def _num(tokens: str) -> int | None:
    parts = tokens.split()
    if all(p.isdigit() for p in parts):
        return int("".join(parts))
    if parts and parts[0] in _TENSW:
        v = _TENSW[parts[0]]
        if len(parts) == 2 and parts[1] in _NUMW:
            v += _NUMW[parts[1]]
        return v
    digits = [str(_NUMW[p]) if p in _NUMW else p for p in parts]
    return int("".join(digits)) if all(d.isdigit() for d in digits) else None


def frequency(norm: str) -> tuple[float, int] | None:
    """(MHz, where it was said) in a transmission: "120 point eight", "126 4", "twenty point eight" (a readback's
    dropped leading 1), "124 point 65". Airband voice only (118 to 137)."""
    for m in FREQ.finditer(norm):
        w = _num(m.group("w"))
        f = m.group("f")
        fr = "".join(str(_NUMW[p]) if p in _NUMW else p for p in f.split())
        if w is None or not fr.isdigit():
            continue
        if w < 100:
            if 28 <= w <= 31 and len(fr) == 2:          # "29.92", "30.01": an altimeter setting read back
                continue
            w += 100
        mhz = float(f"{w}.{fr}")
        before = norm[:m.start()].split()[-1:]
        if before and before[0] in NOT_FREQ_BEFORE:
            continue                                     # "altimeter 29.92", "runway 34, 3 miles": not a frequency
        after = norm[m.end():].split()[:1]
        if after and after[0] in NOT_FREQ_AFTER:
            continue                                     # "... 34 3 miles", "... 30 5 knots"
        if 118.0 <= mhz <= 137.0 and channel_spacing(mhz, eight33=len(fr) == 3):
            return round(mhz, 3), m.start()
    return None


_833 = {5, 10, 15, 30, 35, 40, 55, 60, 65, 80, 85, 90}       # the 8.33 kHz channel names' last two digits


def channel_spacing(mhz: float, eight33: bool = True) -> bool:
    """A real airband channel: on the 25 kHz raster, or (said with three decimals) an 8.33 kHz channel name (118.005,
    132.540 ...). An altimeter read back ("29.92" -> 129.92) or another number is not."""
    khz = round(mhz * 1000)
    return khz % 25 == 0 or (eight33 and khz % 100 in _833)


@dataclass
class Where:
    label: str               # "NY App 120.8", "HPN Ground", "HPN Tower"
    channel: str = ""        # our airband channel, "" when none has it
    mhz: float | None = None
    receiving: bool = False
    at: float = 0.0

    def text(self) -> str:
        if self.channel and self.receiving:
            return self.label
        if self.channel:
            return f"{self.label} · not on now · tracking by ADS-B"
        return f"{self.label} · off our channels · tracking by ADS-B"


def _minute(at: float) -> int:
    d = datetime.fromtimestamp(at, TZ)
    return d.hour * 60 + d.minute


def _sched_mhz(c, at: float) -> float:
    if not c.schedule:
        return float(c.mhz)
    m = _minute(at)
    cur = c.schedule[-1][1]
    for t, f in sorted(c.schedule):
        if m >= t:
            cur = f
    return float(cur)


def _base(label: str) -> str:
    """'NY App 126.4/120.8' -> 'NY App'; 'HPN Ground' -> 'HPN Ground'."""
    return " ".join(w for w in re.split(r"\s+", re.sub(r"[\d./]+", " ", label)) if w)


class Channels:
    """Our airband channels (the config's ChannelCfg: label, mhz, schedule, also) as frequencies."""

    def __init__(self, channels: Iterable = ()):
        self.air = [c for c in channels if getattr(c, "kind", "airband") == "airband"]

    def owner(self, mhz: float):
        for c in self.air:
            if abs(c.mhz - mhz) < MHZ_TOL:
                return c
        for c in self.air:
            if any(abs(f - mhz) < MHZ_TOL for _t, f in c.schedule):
                return c
        return None

    def receiving(self, c, mhz: float, at: float) -> bool:
        if abs(_sched_mhz(c, at) - mhz) < MHZ_TOL:
            return True
        m = _minute(at)
        for other in self.air:
            for f, a, b, *_ in other.also:
                if abs(f - mhz) < MHZ_TOL and (a is None or b is None or a == b or (a <= m < b if a < b else (m >= a or m < b))):
                    return True
        return False

    def where(self, mhz: float | None, facility: str, at: float) -> Where:
        c = self.owner(mhz) if mhz is not None else None
        if c is None and mhz is None and facility:
            fac = {"app": "approach", "dep": "departure"}.get(facility, facility)
            cs = [x for x in self.air if atc_scope.facility(x.label) == ("approach" if fac in ("approach", "departure")
                                                                          else "ground" if fac in ("ground", "clearance", "delivery")
                                                                          else "tower")]
            if fac not in ("center", "centre") and len(cs) == 1:
                c = cs[0]
                mhz = _sched_mhz(c, at)
        if c is not None:
            base = _base(c.label)
            label = f"{base} {mhz:g}" if mhz is not None and base != c.label else c.label
            return Where(label, c.label, mhz, self.receiving(c, mhz, at) if mhz is not None else True, at)
        fac = {"app": "approach", "dep": "departure", "centre": "center"}.get(facility, facility)
        name = {"approach": "NY App", "departure": "NY Dep", "center": "NY Center", "ground": "Ground",
                "tower": "Tower"}.get(fac, "")
        label = " ".join(x for x in (name, f"{mhz:g}" if mhz is not None else "") if x) or "another frequency"
        return Where(label, "", mhz, False, at)


# -- aircraft types (60 Control says a type, ADS-B has an ICAO type code) -------------------------------------------------

TYPE_CODES = {"phenom": ("E50P", "E55P"), "citation": ("C5", "C6", "C7", "C25"), "cessna": ("C1", "C2", "C3", "C4", "C5", "C6", "C7"),
              "challenger": ("CL3", "CL6"), "gulfstream": ("GLF", "G2", "G15", "G28"), "global": ("GLEX", "GL5", "GL7"),
              "learjet": ("LJ",), "lear": ("LJ",), "falcon": ("FA", "F2T", "F900"), "king air": ("BE9", "BE2", "B35"),
              "pilatus": ("PC12", "PC24"), "embraer": ("E1", "E2", "E3", "E5", "E6"), "praetor": ("E545", "E550"),
              "legacy": ("E35L", "E545", "E550"), "hawker": ("H25", "HA4"), "boeing": ("B7",), "airbus": ("A3", "A2"),
              "piper": ("P2", "P3", "P4", "PA"), "cirrus": ("SR2", "SF5"), "beech": ("BE",), "beechcraft": ("BE",),
              "bonanza": ("BE3",), "baron": ("BE5",)}


def type_fits(said: str, code: str) -> bool | None:
    """Whether a type said ("Citation") fits an ADS-B type code ("C68A"); None when it can't say."""
    s, c = (said or "").lower(), (code or "").upper()
    if not s or not c:
        return None
    for k, codes in TYPE_CODES.items():
        if k in s:
            return any(c.startswith(x) for x in codes)
    return None


# (family, its names said, its ICAO type codes' starts): a type said or an ADS-B code resolved to who makes it, so a
# code and a name for one aircraft ("C68A", "Citation"; "G450", "Gulfstream"; "BE20", "King Air") are never two (#380)
FAMILIES = [(f, re.compile(rf"\b(?:{n})\b"), re.compile(rf"(?:{c})[a-z0-9]*$")) for f, n, c in (
    ("cessna", r"cessna|citation|caravan|skyhawk|skylane|mustang|cj ?\d|latitude|longitude|sovereign", r"c\d"),
    ("beech", r"beech\w*|king ?air|bonanza|baron|premier|hawker", r"be\d|b35|h25|ha4|prm"),
    ("gulfstream", r"gulfstream|g ?[1-8]\d0|g ?[ivx]+", r"glf|g15|g28|g[1-8]\d0|ga\dc"),
    ("bombardier", r"bombardier|challenger|global(?: express)?|crj ?\d*|learjet|lear", r"cl\d|glex|gl\d|crj|lj"),
    ("embraer", r"embraer|phenom|praetor|legacy|erj ?\d*|e ?1[79]\d", r"e5[05]|e54|e35|e1[3-9]|e75|e29"),
    ("pilatus", r"pilatus|pc ?(?:6|12|24)", r"pc\d"),
    ("dassault", r"dassault|falcon", r"fa\d|f2th|f900"),
    ("cirrus", r"cirrus|sr ?2[02]|vision jet", r"sr2|sf5"),
    ("piper", r"piper|cherokee|archer|arrow|saratoga|malibu|meridian|seneca|navajo|cheyenne|cub", r"pa\d|p28|p32|p46"),
    ("boeing", r"boeing|b ?7[0-9]7|7[0-9]7", r"b7\d"),
    ("airbus", r"airbus|a ?3[0-8]0|a ?2[12]\d", r"a3\d|a2\d"),
    ("mooney", r"mooney", r"m20"),
    ("diamond", r"diamond|da ?[0-9]{2}", r"da\d|dv2"),
    ("robinson", r"robinson|r ?(?:22|44|66)", r"r22|r44|r66"),
    ("sikorsky", r"sikorsky|black hawk|s ?76|s ?92", r"s76|s92|h60"),
    ("bell", r"bell", r"b06|b4\d"),
)]


def family(said: str) -> frozenset[str]:
    """Who makes the aircraft a name or an ADS-B type code says: {"cessna"} for "Citation" and "C68A"; empty when unknown
    (a generic "business jet", a make not in FAMILIES)."""
    t = airport._TAIL.sub(" ", airport._norm(said or ""))
    out = {f for f, names, _c in FAMILIES if names.search(t)}
    if not out:                                         # an ICAO type code ("c68a", "glf4", "be20", "pc12")
        for tok in [t.replace(" ", "")] + t.split():
            if 2 <= len(tok) <= 4 and tok.isalnum():
                out |= {f for f, _n, codes in FAMILIES if codes.match(tok)}
    return frozenset(out)


def other_aircraft(a: str, b: str) -> bool:
    """Two reports name different aircraft (#380: never one call): both say a tail ("N123AB") and it differs, or both
    resolve to a known maker (family: a name or an ADS-B code) and they share none ("King Air" and "Citation"). Either
    unknown, generic or of an unknown maker: not known to differ (they may join). "C68A" and "Citation", "G450" and
    "Gulfstream", "Global" and "Bombardier": one aircraft."""
    a, b = airport._norm(a or ""), airport._norm(b or "")
    if not a or not b:
        return False
    ta, tb = airport._TAIL.search(a), airport._TAIL.search(b)
    if ta and tb:
        return ta.group(0) != tb.group(0)
    fa, fb = family(a), family(b)
    return bool(fa and fb and not fa & fb)


# -- the watch ----------------------------------------------------------------------------------------------------------


@dataclass
class Track:
    callsign: str
    hex: str | None = None
    type: str = ""
    goaround: list = field(default_factory=list)          # times (words)
    ga_tx: dict = field(default_factory=dict)            # transmission id -> its go-around's time (a re-run replaces it)
    weather: list = field(default_factory=list)          # (at, tid): the weather's words (a miss for the weather)
    adsb_ga: float | None = None                         # the track's go-around (climb after approach)
    abn: list = field(default_factory=list)              # (at, kind, label, strong, tid)
    snippets: list = field(default_factory=list)
    last_at: float = 0.0
    alert_id: int | None = None
    where: Where | None = None
    home: str = ""                                       # the tower channel it was first heard on
    seen_at: float | None = None                         # last on ADS-B
    dist: float | None = None
    practice_at: float | None = None                     # said it is training ("practice", "low approach")

    def key(self) -> str:
        return self.hex or self.callsign


def _same(a: str, b: str) -> bool:
    a, b = (a or "").upper().lstrip("…"), (b or "").upper().lstrip("…")
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 3 and long_.endswith(short)


LEVEL_WORDS = {"1": 1, "2": 2, "3": 3, "one": 1, "won": 1, "two": 2, "three": 3, "i": 1, "ii": 2, "iii": 3,
               "to": 2, "too": 2, "tree": 3}
ALERT_LEVEL = re.compile(r"\balert\s+(?:level\s+)?(?P<n>[123]|one|won|two|three|i{1,3})\b")
ALERT_LOOSE = re.compile(r"\balert\s+(?:level\s+)?(?P<n>to|too|tree)\b")        # misheard: only with the airport in it
LEVEL_CONTEXT = re.compile(r"\b(?:hpn|airport|westchester|runway|rwy|final|aircraft|airplane|plane|jet|declar\w*|"
                           r"souls|arff|inbound|approach|landing)\b")
# a level change said of the open alert ("upgrade to an alert level 2", "downgraded to an alert 1", "now an alert 2")
CHANGE = re.compile(r"\b(?:upgrad\w*|downgrad\w*|escalat\w*|go(?:ing)? to|now|bump\w*(?: it)?(?: up)? to|rais\w*|"
                    r"lower\w*|reduc\w*)\b(?:\s+\w+){0,3}?\s+alert\s+(?:level\s+)?(?:[123]|one|won|two|three|i{1,3})\b")
CANCEL = re.compile(r"\balert\b(?:\s+\w+){0,3}?(?:\s+(?:at|for)\s+(?:the\s+)?(?:airport|hpn|aircraft|airplane|plane))?\s+(?:is\s+|has been\s+|been\s+|was\s+)?(?:cancel+ed|canceling|cancel+ing|"
                    r"terminated|called off|discontinued|no longer in effect)\b|\bcancel+(?:ing|ed)?\s+(?:the\s+)?(?:airport\s+)?alert\b|"
                    r"\bstand(?:ing)? down (?:from )?(?:the )?alert\b|\blanded with(?:out| no) (?:any |a )?(?:incident|issue|problem)s?\b|"
                    r"\bmade a safe landing\b|\b(?:is|are|now)?\s*down safe(?:ly)?\b|\b(?:on the ground|landed) safe(?:ly)?\b|"
                    r"\bsafe(?:ly)? on the (?:ground|deck|runway)\b")
# a cancel is the airport's only with the aircraft or the airport in it (or the open alert's own level)
CANCEL_CONTEXT = re.compile(r"\b(?:aircraft|airplane|plane|jet|helicopter|pilot|flight|hpn|airport|westchester|runway|"
                            r"tower|arff)\b")
# ... and only when it is meant (canceled()); in any doubt the alert stays open, as ending one in trouble is the worse
# mistake. A cancel: no "not", question or "hold off" just before it, and no "once he's down" just after it.
_NO_CANCEL = re.compile(
    r"\b(?:not(?! need\w*| required| necessary)|\w+n t(?! need\w*)|never|cannot|unable|until|unless|once(?! again| more)|when|if|before|"
    r"as soon as|whether|hold(?:ing)? off|wait(?:ing)?|stand(?:ing)? by|negative|no one|nobody|who|ask(?:ed|ing)?|consider\w*|"
    r"prior to|rather than|instead of|part of|(?:should|could|can|may) we|(?:do|does|did) (?:\w+ ){0,3}?want|did)\b")
# right before it: a question ("is the alert canceled"; "that was the alert" is none), or another kind of alert
_NOT_THIS = re.compile(r"(?<!that )(?<!it )(?<!this )\b(?:is|was|has|does)(?: (?:the|that|this|your))?(?: airport)?$|"
                       r"\b(?:alarm|medical|medic|amber|silver|weather|storm|heat|county)(?: company)?(?: s)?(?: the)?$")
_CANCEL_LATER = re.compile(r"^ (?:\w+ ){0,3}?(?:once|unless|if|as soon as|yet|until(?! further)|up to the)\b")
_CANCELING_LATER = re.compile(r"^ (?:\w+ ){0,3}?(?:when|after)\b")
_COPY = re.compile(r"\b(?:do|did) you (?:copy|hear|get|read)(?: that)?\b|\bdidn t (?:hear|copy|get)\b")
_LEVEL_WORD = re.compile(r"level|number|[123]|one|won|two|too?|tree|three|i{1,3}|the|is|has|been|was|now|that|s|just|at|for|"
                         r"airport|aircraft|airplane|plane|jet|hpn|westchester")
# A landing: said of the alert's own aircraft (_SUBJECT, or its type), with only _BETWEEN between the two, and nothing
# just before it that asks, hopes or negates (_NO_LANDING), or makes it another aircraft (_ANOTHER).
_SUBJECT = re.compile(r"\b(?:aircraft|airplane|plane|jet|it|he|she|they|pilot|flight)$")
_BETWEEN = re.compile(r"(?:^| )(?:has|have|had|ve|is|s|are|re|was|were|just|now|also|since|already|then|finally|safely|reported(?:ly)?|"
                      r"been|(?:was |were )?able to (?:get|land|be)|managed to (?:get|land)(?: it| the plane| the aircraft)?|"
                      r"went around(?: once| twice)? and|went around and)$")
_NO_LANDING = re.compile(r"\b(?:is|has|was|did|does|if|once(?! again| more)|when|until|unless|before|after|whether|no|not|on|"
                         r"hop\w+|pray\w*|assum\w+|expect\w*|th(?:ink|inks|ought)|believe|(?:sounds|looks|seems) like|minutes?|miles?|seconds?|question|nobody|who|"
                         r"(?:us|me) know|(?:do|don t) (?:we |you )?know|any word|(?<!we can )(?<!i can )(?<!we )(?<!i )confirm\w*|"
                         r"negative)(?: (?:that|the|our|this|if))*$")
_ANOTHER = re.compile(r"\b(?:other|another|different|first|second|previous|last|next|traffic|preceding|earlier|no)(?: \w+)?$|"
                      r"\b(?:medevac|police|news|small|both)$|\bone of(?: \w+){0,2}$|(?:^|\b(?:that|have|just|and) )one$")
_UNFINISHED = re.compile(r"\b(?:not|\w+n t|never|be|will|ll|should|would|could|no|negative|hold off)$")
_ELSEWHERE = re.compile(r"^ (?:(?:on|in|into|near|off) (?:the |a |runway |rwy )?(?!(?:the|a|runway|rwy|airport|field|hpn|westchester|ramp|taxiway|"
                        r"ground|deck|one|three|[13]|16|34|11|29)\b)\w|at (?:the |a )?(?!(?:the|a|airport|field|hpn|westchester|this|\d{3,4}\w?)\b)\w)")
# down, but not all well; or not over at all, whoever says canceled
_TROUBLE = re.compile(r"\b(?:fire(?! (?:units?|dep\w+|control|engines?|trucks?|apparatus|companies|chief))|smok\w+|flames?|evacuat\w+|"
                      r"collaps\w+|leak\w*|crash\w*|trees?|woods|water|reservoir|river|pond|injur\w+|skidd\w+|off the runway|"
                      r"brakes?|blown|disabled|pains?|patients?|belly|fold\w*|gear up|odou?r|fumes|in a field|short of|divert\w*|"
                      r"request\w*|continu\w*|keep (?:\w+ )?(?:\w+ )?coming|stays? in place)\b")
_NO_TROUBLE = re.compile(r"\b(?:no|without|not on|negative|any)(?: (?!incident|issue|problem)\w+(?: or| and)?)? $")
_NOT_OVER = re.compile(r"\b(?:still|back|is|remains?) (?:\w+ ){0,2}?(?:inbound|circling|airborne|in the air|in the pattern|in effect|"
                       r"flying|on (?:a |the )?(?:\w+ ){0,2}?final)\b|\bstill (?:up|out|active|open)\b|\bback on$|\bback on (?!the\b|scene)|"
                       r"\bmiles? out\b|\bquestion$|\bstill on(?! the\b)|"
                       r"(?<!after )\bgoing around\b|\b(?:correction|ignore the last|too early|not the one|coming back|one more coming)\b|"
                       r"\b(?:were|was) going to cancel|^if |\b(?:by mistake|in error)\b")
_PLAIN = re.compile(r"\b(?:landed|on the ground)\b")       # said with a real cancel: enough for "Aircraft landed" (landed())
_CLAUSE = re.compile(r"((?:[^,;:.!?]|\.(?=\d))+)([,;:.!?]*)")
_CANCEL_WORDS = re.compile(r"\bcancel|\bterminated\b|\bcalled off\b|\bstand(?:ing)? down\b|\bdiscontinued\b|\bno longer\b")
# A level said in a part of the sentence that takes it back, asks or only thinks of it: not declared there (_declared_levels)
_LEVEL_GONE = re.compile(r"\bcancel(?:ed|ing)? (?:the )?(?:airport )?alert\b|"
                         r"\balert(?: level)? \w+(?: (?:at|for|on) (?:the |a )?\w+(?: \w+)?)??"
                         r"(?: (?:has|is|was|been|being|not|never|yet|they|s|t|isn|hasn|wasn))* (?:canceled|terminated|called off)\b")
_JUST_CANCELED = re.compile(r"(?:(?:is|has|been|was|now|that|s|it|also) ){0,4}(?:canceled|cancelled|terminated|called off)(?: at \w+| now)?")
_LEVEL_UNSURE = re.compile(r"\b(?:if|when|once|unless|is this|is that|is it|was that|stand(?:ing)? by|possible|possibly|asked|"
                           r"asking|should we|or go|did|not an?)\b")        # before the level; after it, it is about something else
_LEVEL_NEVER = re.compile(r"\b(?:never|no alert)\b")


def _clauses(text: str) -> list[tuple[str, bool]]:
    """The parts of a sentence, as _norm words, and whether each ends as a question."""
    return [(n, "?" in end) for n, end in ((airport._norm(c), end) for c, end in _CLAUSE.findall(text)) if n]


def _declared_levels(text: str, loose: bool) -> list[int]:
    """The levels said to be so, each part of the sentence for itself: "alert one is canceled, alert level three, plane
    crashed" -> [3]; "did they cancel alert level two" -> []."""
    parts, out = _clauses(text), []
    for (c, asked), (after, _q) in zip(parts, [*parts[1:], ("", False)]):
        c = re.sub(r"\bonce (?:again|more)\b", " ", c)
        if asked or _LEVEL_GONE.search(c) or _LEVEL_NEVER.search(c) or _JUST_CANCELED.fullmatch(after):
            continue
        said = [*ALERT_LEVEL.finditer(c), *(ALERT_LOOSE.finditer(c) if loose else ())]
        out += [LEVEL_WORDS[m.group("n")] for m in sorted(said, key=lambda m: m.start()) if not _LEVEL_UNSURE.search(c[:m.end()])]
    return out


def _spelled(words: list[str]) -> str:
    """"november one echo x-ray" and "n1ex" -> "n1ex"."""
    words = " ".join(words).replace("x ray", "xray").split()
    return "".join(str(airport._NUM[w]) if w in airport._NUM else atc.LETTERS[w].lower() if w in atc.LETTERS else w for w in words)


def _callsign(head: str, ours: Iterable[str]) -> str:
    """The alert's own callsign that ends these words, as they say it, or ''."""
    words = head.split()
    for x in ours:
        x = airport._norm(x).replace(" ", "")
        if len(x) >= 4 and any(c.isdigit() for c in x):
            for k in range(1, min(len(words), 8) + 1):
                if _spelled(words[-k:]) == x:
                    return " ".join(words[-k:])
    return ""


def _cancel_meant(before: str, said: str, after: str) -> bool:
    """before / after: the words of its part of the sentence round the cancel phrase (said)."""
    if _NO_CANCEL.search(" ".join(_COPY.sub(" ", before).split()[-6:])) or (_NOT_THIS.search(before) and not (said.startswith("canceling") and re.search(r"\w \w+ is$", before))):
        return False
    inside = re.sub(r"^alert | ?(?:cancel\w*|terminated|called off|discontinued|no longer in effect)$", "", said).split()
    if said.startswith("alert") and not all(_LEVEL_WORD.fullmatch(w) or airport._TYPES.search(w) for w in inside):
        return False                                       # "alert one, ambulance canceled", "alert is not canceled"
    whom = re.match(r"^ for (?:the |a )?(\w+)", after)
    if whom and not (_LEVEL_WORD.fullmatch(whom.group(1)) or airport._TYPES.search(whom.group(1)) or whom.group(1) in ("now", "all", "units")):
        return False                                       # "alert canceled for the drone"
    return not (_CANCEL_LATER.search(after) or ("canceled" not in said and _CANCELING_LATER.search(after)))


def _landing_meant(before: str, previous: str, after: str, text: str, ours: Iterable[str]) -> bool:
    """The alert's own aircraft is down at the airport, and all is well (previous: the part of the sentence before)."""
    for m in _TROUBLE.finditer(text):
        if not _NO_TROUBLE.search(text[:m.start()]):
            return False
    if _ELSEWHERE.search(after) or re.match(r"^ (?:yet|or not|question)\b", after) or previous.split()[-1:] == ["negative"]:
        return False
    head = before
    while (cut := _BETWEEN.sub("", head).strip()) != head:
        head = cut
    if not head:                                           # "alert one is over, landed without incident"
        if _UNFINISHED.search(previous) or re.match(r"(?:has|is|was|did)\b", before):
            return False
        head = previous if _SUBJECT.search(previous) or any(m.end() == len(previous) for m in airport._TYPES.finditer(previous)) else ""
        if not head:
            return True
    kind = next((m for m in airport._TYPES.finditer(head) if m.end() == len(head)), None)
    m, own = _SUBJECT.search(head), _callsign(head, ours)
    if m is None and kind is None and not own:             # "the crew", "Airline 1234", "will be", "is minutes from"
        return False
    lead = head[:-len(own)].strip() if own else head[:(kind or m).start()].strip()
    if kind is not None and not own and kind.group(0) in ("helicopter", "airliner") and any(ours) and kind.group(0) not in " ".join(ours).lower():
        return False
    if kind is not None and not own and any(x and other_aircraft(x, kind.group(0)) for x in ours):
        return False
    return not (_ANOTHER.search(lead) or _NO_LANDING.search(lead))


def _over(text: str, ours: Iterable[str], phrase: re.Pattern = CANCEL) -> Iterable[str]:
    """Each such phrase of a transmission that is meant, read in its own part of the sentence: "canceled" | "landed"."""
    ours, parts = tuple(x for x in ours if x), _clauses(text)
    norm, starts, at = " ".join(c for c, _asked in parts), [], 0
    for c, _asked in parts:
        starts.append(at)
        at += len(c) + 1
    if _NOT_OVER.search(norm):
        return
    for m in phrase.finditer(norm):
        a = m.start() + len(m.group(0)) - len(m.group(0).lstrip())
        k = max(i for i, x in enumerate(starts) if x <= a)
        end = min((x - 1 for x in starts if x >= m.end()), default=len(norm))
        if any(asked for (_c, asked), x in zip(parts, starts) if starts[k] <= x < m.end()):
            continue                                       # "the aircraft landed safely?"
        previous = parts[k - 1][0] if k else ""
        before, said, after = norm[starts[k]:a].strip(), m.group(0).strip(), norm[m.end():end]
        if _CANCEL_WORDS.search(said):
            if re.fullmatch(r"(?:.* )?(?:hold off|negative|no|not|never|\w+n t)", previous):
                before = f"{previous} {before}"
            if _cancel_meant(before, said, after):
                yield "canceled"
        elif _landing_meant(before, previous, after, norm, ours):
            yield "landed"


def canceled(text: str, ours: Iterable[str] = ()) -> bool:
    """60 Control says the airport's alert is over: canceled, or its aircraft safely down. ours: the types and callsigns
    heard of the alert's aircraft."""
    return any(_over(text, ours))


def landed(text: str, ours: Iterable[str] = ()) -> bool:
    """It says that the alert's own aircraft is safely down at the airport (how an ended one is worded: the pushes, the
    page, the app). With a real cancel a plain "landed" or "on the ground" is enough."""
    ours = tuple(ours)
    said = set(_over(text, ours))
    return "landed" in said or ("canceled" in said and "landed" in _over(text, ours, _PLAIN))


CAR = re.compile(r"\bcar (\d{2,5})\b")                 # the airport car that declares it ("car 9901")
DRILL = re.compile(r"\b(?:drill|exercise|tabletop|simulated|this is a test)\b")
OTHER_AIRPORTS = re.compile(r"\b(?:danbury|teterboro|laguardia|la guardia|kennedy|jfk|newark|stewart|bradley|islip|macarthur|"
                            r"oxford|sikorsky|tweed|bridgeport|poughkeepsie|dutchess|sullivan|republic|farmingdale)\b")
OUR_AIRPORT = ("westchester", "west chester", "hpn", "white plains")    # [atc] airport_names: ours (STT splits one)


def other_airport(norm: str, ours: Iterable[str] = OUR_AIRPORT) -> bool:
    """Another airport named from OTHER_AIRPORTS ("Danbury airport has an alert 1"), and none of ours: not HPN's alert.
    Only those names: "airport car 9901", "the airport alert" and an unknown "<word> airport" stay ours."""
    if any(re.search(rf"\b{re.escape(o)}\b", norm) for o in ours):
        return False
    return bool(OTHER_AIRPORTS.search(norm))


FINAL = re.compile(r"\b(?P<n>\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen)[ -]?(?:mile|miles|mi)"
                   r"\s+final\b")
PROBLEM_60 = [
    (re.compile(r"\b(?:flaps?|flat|flats)\s+(?:issue|issues|problem|problems|fail\w*|stuck|indication|malfunction)\b|"
                r"\b(?:no|partial) flaps\b"), "flaps"),
    (re.compile(r"\b(?:landing\s+|nose\s+|main\s+)?gear\b"), "gear"),
    (re.compile(r"\bhydraulic"), "hydraulics"),
    (re.compile(r"\bengine\b"), "engine"),
    (re.compile(r"\bsmoke\b"), "smoke"),
    (re.compile(r"\bfire\b"), "fire"),
    (re.compile(r"\bfuel\b"), "fuel"),
    (re.compile(r"\bbird"), "bird strike"),
    (re.compile(r"\btires?\b"), "tire"),
    (re.compile(r"\bmedical\b"), "medical"),
    (re.compile(r"\bpressuri"), "pressurization"),
]


def levels(norm: str, loose: bool = False) -> list[int]:
    """The alert levels said, in order ("cancel the alert 1, upgrading to alert level 2" -> [1, 2]); loose: with the
    misheard "alert level to / tree" too (only when the airport is in it)."""
    found = [(m.start(), LEVEL_WORDS[m.group("n")]) for m in ALERT_LEVEL.finditer(norm)]
    if loose:
        found += [(m.start(), LEVEL_WORDS[m.group("n")]) for m in ALERT_LOOSE.finditer(norm)]
    return [n for _p, n in sorted(found)]


def level_of(norm: str) -> int | None:
    lv = levels(norm)
    return lv[0] if lv else None


def has_context(norm: str) -> bool:
    rest = ALERT_LOOSE.sub(" ", ALERT_LEVEL.sub(" ", norm))
    return bool(LEVEL_CONTEXT.search(rest) or airport._AIRPORT.search(rest) or airport._TYPES.search(rest))


def facts(norm: str) -> dict:
    """What the declaration says about the aircraft: {type, problem, runway, final_nm}."""
    rest = ALERT_LOOSE.sub(" ", ALERT_LEVEL.sub(" ", norm))
    f = airport.fields(norm)
    problem = next((name for rx, name in PROBLEM_60 if rx.search(rest)), "") or f.get("acft_nature", "")
    fin = FINAL.search(rest)
    fnm = None
    if fin:
        v = fin.group("n")
        fnm = int(v) if v.isdigit() else airport._NUM.get(v)
    return {"type": f.get("acft_type", ""), "problem": problem, "runway": f.get("acft_runway", ""), "final_nm": fnm}


def declaration(text: str, context: bool = True) -> dict | None:
    """60 Control's "alert level N" declared for the airport: {level, type, problem, runway, final_nm, drill}; None when
    it isn't one: no level, a cancel, another airport, or nothing about the airport or an aircraft in it (context=False:
    the caller knows the airport's alert is open)."""
    norm = airport._norm(text)
    if other_airport(norm, OUR_AIRPORT):
        return None
    ctx = has_context(norm)
    change = CHANGE.search(norm)
    lv = levels(norm, loose=ctx)
    if not lv or (CANCEL.search(norm) and not change):
        return None
    if context and not ctx:
        return None
    return {"level": lv[-1] if change else lv[0], **facts(norm), "drill": bool(DRILL.search(norm))}


def level_title(d: dict) -> str:
    """'HPN Alert 1 · standby · Citation · flaps · 5 mi final RWY 16' (Alert 1: PCFD stands by; 2 and 3: responds)."""
    parts = [f"HPN Alert {d['level']}"] + (["standby"] if int(d["level"]) == 1 else [])
    if d.get("type"):
        parts.append(d["type"])
    if d.get("problem"):
        parts.append(d["problem"])
    fin = f"{d['final_nm']} mi final" if d.get("final_nm") else ""
    rw = f"RWY {d['runway']}" if d.get("runway") else ""
    if fin or rw:
        parts.append(" ".join(x for x in (fin, rw) if x))
    return " · ".join(parts)


class AirportWatch:
    """The CAD's watch (cad.airport_watch): heard_atc() for every airband transcript, heard_radio() for every fire one,
    tick() for every Aircraft layer picture. The module doc."""

    def __init__(self, alerts, airband: Iterable[str] = (), fire_channels: Iterable[str] = (),
                 fire_talkgroups: Iterable[int] = (301, 307, 333), log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time):
        self.alerts, self.log, self.clock = alerts, log, clock
        self.airband = set(airband)
        self.fire_channels = set(fire_channels)        # "": any channel that isn't airband nor P25
        self.fire_talkgroups = set(fire_talkgroups)
        self.channels = Channels(())
        self.aircraft: Callable[[], list[dict]] = lambda: []
        self.incident_levels: frozenset[int] = frozenset(INCIDENT_LEVELS)
        self.active: Callable[[], bool] = lambda: True    # live: False on a station forwarding to a hub (the CAD of
                                                          # record raises the alert, push and incident, from the same transcript)
        self.enabled = True                               # [atc] enabled (the app's): the airband side only (heard_atc,
                                                          # tick); 60 Control's alert levels (heard_radio) always
        self.airport_names: tuple[str, ...] = OUR_AIRPORT    # ours, when another is named too ([atc] airport_names)
        self.cad = getattr(alerts, "cad", None)
        self.store = getattr(alerts, "store", None)
        self._index: atc.TelephonyIndex | None = None
        self.tracks: dict[str, Track] = {}
        self._last: dict[str, tuple[float, str]] = {}   # channel -> (when, track key): the exchange
        self._arriving: dict[str, float] = {}           # hex -> last seen arriving (the track's go-around)
        self._adsb_ga: dict[str, float] = {}            # hex -> when its track showed a go-around
        self._orphans: dict[str, list] = {}             # channel -> [(at, snippet, hits, go-around, weather)]: nobody named yet
        self._atc_seen: dict[str, float] = {}           # airband transmission id -> when: a re-run replaces it
        self._said: dict[str, dict] = {}                # fire-radio transmission id -> {row, level, change, at}: per tx
        self._lock = threading.RLock()
        self.raised = 0
        # #1070: who pushes the airport's pre-alerts (the intel engine's airport_mode, the app sets it): "legacy" this
        # watch's own push; "intel" its pre-alert raised unpushed (60 Control's column, what an alert level attaches
        # to) and the story handed to the intel airport pack: to_intel(tid, aircraft), the story's last transmission
        self.prealerts: Callable[[], str] = lambda: "legacy"
        self.to_intel: Callable[[str, dict], object] | None = None
        # on_pushed(tids, at): this watch pushed a pre-alert ("legacy"): the transmissions it says (the intel engine's
        # legacy_pushed: that call's airport events count as pushed, so a flip to "intel" never pushes it again)
        self.on_pushed: Callable[[list, float], object] | None = None

    def configure(self, channels: Iterable = (), aircraft: Callable[[], list[dict]] | None = None,
                  incident_levels: Iterable[int] = (2, 3), enabled: bool = True,
                  airport_names: Iterable[str] = OUR_AIRPORT) -> None:
        self.enabled = bool(enabled)
        self.airport_names = tuple(dict.fromkeys(str(x).lower().strip() for x in airport_names if str(x).strip()))
        self.channels = Channels(channels)
        self.airband |= {c.label for c in self.channels.air}
        if aircraft is not None:
            self.aircraft = aircraft
        # Alert 1 is a standby (the department): never an incident, whatever the setting says (config.py rejects it)
        self.incident_levels = frozenset(int(x) for x in incident_levels if int(x) in INCIDENT_LEVELS)

    @property
    def index(self) -> atc.TelephonyIndex:
        if self._index is None:
            self._index = atc.TelephonyIndex.load()
        return self._index

    def _planes(self) -> list[dict]:
        try:
            return [a for a in (self.aircraft() or []) if isinstance(a, dict)]
        except Exception:  # noqa: BLE001
            return []

    # -- ADS-B ---------------------------------------------------------------------------------------------------------

    def _observe(self, planes: Sequence[dict], now: float) -> None:
        for p in planes:
            h = p.get("hex")
            if not h:
                continue
            ph = p.get("phase") or ""
            if ph == "arriving":
                self._arriving[h] = now
            elif ph in ("near", "departing", "low") and now - self._arriving.get(h, -1e9) <= ADSB_ARRIVING_S:
                vr = p.get("vr")
                d = p.get("dist")
                if (not isinstance(vr, (int, float)) or vr >= 0) and (not isinstance(d, (int, float)) or d <= ADSB_GA_NM):
                    self._adsb_ga.setdefault(h, now)
        for memo in (self._arriving, self._adsb_ga):
            for h in [h for h, t in memo.items() if now - t > 3600]:
                del memo[h]
        for tr in self.tracks.values():
            if tr.hex and tr.hex in self._adsb_ga and tr.adsb_ga is None:
                tr.adsb_ga = self._adsb_ga[tr.hex]

    # -- who ---------------------------------------------------------------------------------------------------------

    def _who(self, ch: str, text: str, rec: dict | None, planes: list[dict], at: float,
             keen: bool = False, ground: bool = False) -> tuple[str, str | None, dict, str]:
        """(callsign, hex, the plane, how): the talker record's aircraft or the callsign heard ("named"), else the last
        aircraft named on the channel when it is one this watch follows and nobody else was named since ("exchange"),
        else (keen: a go-around or an abnormal phrase heard; not ground: nothing says it is on the ground) the one
        airborne aircraft whose track just went around ("adsb"); else nobody (the transmission waits, an orphan)."""
        ac = (rec or {}).get("aircraft") or None
        if not ac and (rec or {}).get("exchange"):
            ex = rec["exchange"]
            ac = {"callsign": ex.get("subject"), "hex": ex.get("hex") or None} if ex.get("subject") else None
        if ac and ac.get("callsign"):
            h = ac.get("hex") or None
            return str(ac["callsign"]).upper(), h, next((p for p in planes if h and p.get("hex") == h), {}), \
                ("named" if (rec or {}).get("aircraft") else "exchange")
        att = atc.attribute(text, self.index, atc_scope.planes_for(ch, planes))
        if att is not None and not att.after_number:
            if att.hex is not None and att.confidence >= 0.4:
                return (att.callsign or att.spoken).upper(), att.hex, \
                    next((p for p in planes if p.get("hex") == att.hex), {}), "named"
            if att.spoken:
                tr = next((t for t in self.tracks.values() if _same(t.callsign, att.spoken)), None)
                if tr is not None:
                    return tr.callsign, tr.hex, next((p for p in planes if tr.hex and p.get("hex") == tr.hex), {}), "named"
                if not att.spoken.startswith("…"):
                    return att.spoken.upper(), None, {}, "named"
        last = self._last.get(ch)                        # (when, callsign, hex) of the LAST aircraft named, any
        if last:
            tr = self._track(last[1], last[2], {}, create=False)
            if tr is not None:
                gap = EXCHANGE_ABN_S if (tr.goaround or tr.abn) else EXCHANGE_S   # the aircraft in trouble keeps talking
                if at - last[0] <= gap:
                    return tr.callsign, tr.hex, next((p for p in planes if tr.hex and p.get("hex") == tr.hex), {}), "exchange"
        if keen and not ground:                          # nobody named: the one airborne aircraft whose track went around
            ga = [p for p in atc_scope.planes_for(ch, planes) if p.get("hex") in self._adsb_ga
                  and 0 <= at - self._adsb_ga[p["hex"]] <= ADSB_ARRIVING_S and (p.get("flight") or p.get("reg"))
                  and airborne(p, True)]
            if len(ga) == 1:
                p = ga[0]
                return str(p.get("flight") or p.get("reg")).strip().upper(), p["hex"], p, "adsb"
        return "", None, {}, ""

    def _track(self, cs: str, h: str | None, plane: dict, create: bool) -> Track | None:
        tr = None
        if h:
            tr = next((t for t in self.tracks.values() if t.hex == h), None)
        if tr is None and cs:
            tr = next((t for t in self.tracks.values() if _same(t.callsign, cs)), None)
        if tr is None:
            if not create or not cs:
                return None
            tr = Track(cs, h)
            self.tracks[tr.key()] = tr
        if h and not tr.hex:
            self.tracks.pop(tr.key(), None)
            tr.hex = h
            self.tracks[tr.key()] = tr
        if cs and (tr.callsign.startswith("…") or (plane and len(cs) > len(tr.callsign))):
            tr.callsign = cs
        if plane:
            tr.type = plane.get("type") or tr.type
        return tr

    # -- airband -------------------------------------------------------------------------------------------------------

    def heard_atc(self, t: dict, rec: dict | None = None) -> dict | None:
        """One airband transcript {id, source, start, end, text} (the written form, sizeup/atc_normalize.py), with its
        ATC talker record when there is one. The pre-alert it raised or added to."""
        ch = str(t.get("source") or "")
        text = str(t.get("text") or "").strip()
        if not text or (self.airband and ch not in self.airband):
            return None
        at = float(t.get("end") or t.get("start") or self.clock())
        now = self.clock()
        stale = now - float(t.get("start") or at) > STALE_S       # a re-run or a late clip: never raises
        norm = fuzzy(atc.normalize(text))
        practice = bool(PRACTICE.search(norm))
        ga = "" if practice else go_around(norm)
        planes = self._planes()
        tid = str(t.get("id") or "")
        with self._lock:
            self._observe(planes, now)
            self._forget(now)
            if tid and tid in self._atc_seen and not stale:   # a re-run: it replaces what that transmission said before
                self._unsay(tid)
            if tid:
                self._atc_seen[tid] = now
            keen = not practice and bool(ga or abnormal(norm) or (FLAT_END.search(norm) and self._orphans_on(ch, at)))
            cs, h, plane, how = self._who(ch, text, rec, planes, at, keen=keen, ground=bool(GROUND_CUE.search(norm)))
            if how == "named":                            # every aircraft named: an exchange never reaches past it
                self._last[ch] = (at, cs, h)
            tr = self._track(cs, h, plane, create=False) if cs else None
            if FLAT_END.search(norm) and (ga or (tr is not None and any(0 <= at - g <= EXCHANGE_ABN_S for g in tr.goaround))
                                          or self._orphans_on(ch, at)):
                norm = FLAT_END.sub(lambda m: m.group(0).rsplit(" ", 1)[0] + " flap problem", norm)   # cut off: "a flat"
            hits = [] if practice else abnormal(norm)
            if hits and cs and how != "adsb" and aimed_elsewhere(norm, self._called_first(text), plane, hits):
                hits = []                                 # the controller's words to it about another aircraft
            wx = not practice and bool(WEATHER.search(norm))
            snip = {"id": str(t.get("id") or ""), "at": at, "channel": ch, "text": text[:400],
                    "hits": [w for _a, w in hits] + ([ga] if ga else []), "context": not (hits or ga)}
            if stale:
                if tr is not None and tr.alert_id is not None:
                    return self._more(tr, dict(snip, context=True), False, False)    # on the open one, nothing more
                return None
            if not cs:
                if hits or ga:                            # nobody named: the next aircraft named (or ADS-B's go-around)
                    self._orphans.setdefault(ch, []).append((at, snip, hits, ga, wx))
                return None
            orphans = self._take_orphans(ch, at, cs, h, plane) if how == "named" else []
            tr = self._track(cs, h, plane, create=bool(hits or ga or orphans or practice))
            if tr is None:
                return None
            if tr.hex and tr.adsb_ga is None and tr.hex in self._adsb_ga:
                tr.adsb_ga = self._adsb_ga[tr.hex]
            if plane:
                tr.seen_at, tr.dist = now, plane.get("dist") if isinstance(plane.get("dist"), (int, float)) else tr.dist
            tr.last_at = at
            if practice:
                tr.practice_at = at
            if atc_scope.facility(ch) == "tower" and not tr.home:
                tr.home = ch
            for o_at, o_snip, o_hits, o_ga, o_wx in orphans + [(at, snip, hits, ga, wx)]:
                if o_ga:
                    tr.goaround.append(o_at)
                    if o_snip["id"]:
                        tr.ga_tx[o_snip["id"]] = o_at
                if o_wx:
                    tr.weather.append((o_at, o_snip["id"]))
                for a, _w in o_hits:
                    tr.abn.append((o_at, a.kind, a.label, a.strong, o_snip["id"]))
                if o_hits or o_ga or (orphans and o_snip is snip):     # (the one that named it: context)
                    tr.snippets = [x for x in tr.snippets if x["id"] != o_snip["id"]][-10:] + [o_snip]
            moved = self._handoff(tr, ch, norm, at)
            if tr.alert_id is not None:
                for o in orphans:
                    self._more(tr, o[1], True, False)
                return self._more(tr, snip, bool(hits or ga or orphans), moved)
            return self._maybe_raise(tr, ch, at, tid)

    def _called_first(self, text: str) -> bool:
        """The transmission starts with a callsign (the controller calling an aircraft; a pilot ends with it)."""
        try:
            ms = [m for m in atc.find_mentions(text, self.index) if m.alone]
        except Exception:  # noqa: BLE001
            return False
        return bool(ms) and min(m.start for m in ms) == 0

    def _unsay(self, tid: str) -> None:
        """A re-run of transmission tid (a re-transcription): what it said before is taken back, so the new reading
        replaces it (never stacks on it)."""
        for tr in self.tracks.values():
            tr.abn = [x for x in tr.abn if x[4] != tid]
            tr.weather = [x for x in tr.weather if x[1] != tid]
            g = tr.ga_tx.pop(tid, None)
            if g is not None and g in tr.goaround:
                tr.goaround.remove(g)
        for ch, waiting in self._orphans.items():
            self._orphans[ch] = [o for o in waiting if o[1]["id"] != tid]

    def _orphans_on(self, ch: str, at: float) -> bool:
        return any(0 <= at - o[0] <= ORPHAN_S for o in self._orphans.get(ch, ()))

    def _take_orphans(self, ch: str, at: float, cs: str, h: str | None, plane: dict) -> list:
        """The waiting no-callsign transmissions, for the aircraft just named, when it can be theirs: airborne
        (never one on the ground or departing), and no OTHER aircraft's track just went around (that one is likelier:
        they wait). Not this one's: they stay, until ORPHAN_S."""
        waiting = [o for o in self._orphans.get(ch, []) if 0 <= at - o[0] <= ORPHAN_S]
        self._orphans[ch] = waiting
        if not waiting:
            return []
        mine = bool(h) and 0 <= at - self._adsb_ga.get(h, -1e9) <= ADSB_ARRIVING_S
        if airborne(plane, mine) is False:
            return []
        others = [x for x, t in self._adsb_ga.items() if x != h and 0 <= at - t <= ADSB_ARRIVING_S]
        if others and not mine:
            return []
        self._orphans[ch] = []
        return waiting

    def _forget(self, now: float) -> None:
        for k in [k for k, tr in self.tracks.items() if tr.alert_id is None and now - tr.last_at > KEEP_S]:
            del self.tracks[k]
        for memo, keep in ((self._atc_seen, KEEP_S), (self._said, LEVEL_KEEP_S)):
            if len(memo) > 200:
                for k in [k for k, v in memo.items() if now - (v if isinstance(v, float) else v["seen"]) > keep]:
                    del memo[k]

    def _handoff(self, tr: Track, ch: str, norm: str, at: float) -> bool:
        """A frequency change for the aircraft of an open pre-alert, or the aircraft heard elsewhere: its Where. True
        when it changed."""
        if tr.alert_id is None:
            return False
        old = tr.where.label if tr.where else ""
        fq = frequency(norm)
        fac = _FACILITY.search(norm)
        said_handoff = bool(_HANDOFF.search(norm))
        readback = fq is not None and len(norm[:fq[1]].split()) <= 2     # a readback starts with it: "20.8, <callsign>"
        if (fq is not None and (said_handoff or readback)) or (fq is None and said_handoff and fac
                                                               and fac.group("f") not in ("tower",)):
            w = self.channels.where(fq[0] if fq else None, fac.group("f") if fac else "", at)
            if w.channel != ch:
                tr.where = w
        elif tr.where is not None and ch == tr.where.channel:
            tr.where.receiving = True                     # heard there: on it
        elif tr.where is not None and ch != tr.where.channel and (not self.airband or ch in self.airband) \
                and (_RETURN.search(norm) or at - tr.where.at > RETURN_S):
            # heard on another of ours (the tower again: "on the visual 34"; not the hand-off's own last words)
            tr.where = Where(f"back on {ch}" if atc_scope.facility(ch) == "tower" else ch, ch, None, True, at)
        elif tr.where is None and ch in self.airband and atc_scope.facility(ch) != "tower":
            tr.where = Where(ch, ch, None, True, at)
        return (tr.where.label if tr.where else "") != old

    def _story(self, tr: Track, at: float) -> tuple[str, float] | None:
        """(rule, confidence) when the aircraft's last WINDOW_S makes a pre-alert, else None:
          goaround   a go-around (words or track) and a STRONG phrase, or two kinds or more
          abnormal   one transmission with two strong kinds, or three kinds with one strong ("a flap fail indication, we
                     may go to a different airport, we have to run a checklist")
          repeated   abnormal phrases in two transmissions or more, one of them strong
        A divert with fuel remaining is one kind (the weather's plan); an exchange that says it is training counts for
        nothing."""
        if tr.practice_at is not None and abs(at - tr.practice_at) <= WINDOW_S:
            return None
        abn = [x for x in tr.abn if at - x[0] <= WINDOW_S]
        if not abn:
            return None
        ga = [g for g in tr.goaround if abs(at - g) <= WINDOW_S] or ([tr.adsb_ga] if tr.adsb_ga and at - tr.adsb_ga <= WINDOW_S else [])
        kind = lambda k: "divert" if k == "fuel_left" else k        # noqa: E731
        kinds = {kind(x[1]) for x in abn}
        strong = {x[1] for x in abn if x[3]}
        if not strong and any(abs(at - w[0]) <= WINDOW_S for w in tr.weather):
            return None                                   # a miss for the weather, the alternate: the weather's plan
        by_tx: dict[str, list] = {}
        for x in abn:
            by_tx.setdefault(x[4], []).append(x)
        single = any(len({y[1] for y in v if y[3]}) >= 2 or (len({kind(y[1]) for y in v}) >= 3 and any(y[3] for y in v))
                     for v in by_tx.values())
        adsb = 0.15 if tr.adsb_ga and at - tr.adsb_ga <= WINDOW_S else 0.0
        base = 0.1 * (len(by_tx) - 1) + (0.1 if strong else 0.0) + 0.05 * max(0, len(kinds) - 1) + adsb
        if ga and (strong or len(kinds) >= 2):
            return "goaround", min(0.95, 0.6 + base)
        if single:
            return "abnormal", min(0.95, 0.55 + base)
        if len(by_tx) >= 2 and strong:
            return "repeated", min(0.95, 0.5 + base)
        return None

    def _labels(self, tr: Track, at: float) -> list[str]:
        return list(dict.fromkeys(x[2] for x in tr.abn if at - x[0] <= 3 * WINDOW_S))

    def _lines(self, tr: Track, plane: dict | None = None) -> list[list[str]]:
        """The card's lines (the 60 Control alert's line kept)."""
        p = plane or {}
        acft = tr.callsign + (f" · {tr.type}" if tr.type else "")
        out = [["Aircraft", acft]]
        row = self._row(tr.alert_id)
        if not ((row or {}).get("data", {}).get("alert_level")):
            out.append(["Status", "possible incoming"])    # the earliest warning: never an incident by itself
        labels = self._labels(tr, tr.last_at)
        labels = [x for x in labels if x != "a problem"] or labels           # the vague one only when it's all there is
        out.append(["Heard", " · ".join((["go-around"] if tr.goaround else []) + labels) or "—"])
        if tr.adsb_ga:
            out.append(["ADS-B", "go-around (climb after approach)"])
        if p:
            bits = []
            if isinstance(p.get("alt"), (int, float)):
                bits.append(f"{int(p['alt']):,} ft")
            elif p.get("alt") == "ground":
                bits.append("GND")
            if isinstance(p.get("dist"), (int, float)):
                bits.append(f"{p['dist']} NM")
            if p.get("phase"):
                bits.append(p["phase"])
            if bits:
                out.append(["Track", " · ".join(bits)])
        if tr.where is not None:
            out.append(["Where", tr.where.text()])
        out += [list(x) for x in ((row or {}).get("data", {}).get("lines") or []) if x and x[0] in ("Alert", "Event")]
        return out

    def _acft(self, tr: Track, plane: dict) -> dict:
        a = {"callsign": tr.callsign, "hex": tr.hex, "spoken": tr.callsign, "match": 1.0 if tr.hex else 0.0}
        for k in ("type", "model", "reg", "lat", "lon", "alt", "gs", "trk", "phase", "rwy", "dist", "pos_at"):
            if plane.get(k) is not None:
                a[k] = plane[k]
        if tr.type and "type" not in a:
            a["type"] = tr.type
        return a

    def _alert(self, tr: Track, ch: str, at: float, rule: str, conf: float, snips: list[dict]) -> AirportAlert:
        plane = next((p for p in self._planes() if tr.hex and p.get("hex") == tr.hex), {})
        labels = self._labels(tr, at)
        things = ", ".join(([x for x in labels if x != "a problem"] or labels)[:3])     # the title: the three that say most
        head = "go-around" if rule == "goaround" or tr.goaround else "abnormal"
        who = tr.callsign + (f" ({tr.type})" if tr.type else "")
        title = f"HPN ATC: {head} · {things} · {who}"
        detail = f"{'go-around and ' if rule == 'goaround' else ''}abnormal phrases · {ch}"
        return AirportAlert(source="atc", kind="abnormal", subject=f"acft:{tr.callsign}", title=title, detail=detail,
                            confidence=round(conf, 2), at=at, channel=ch, group="", snippets=snips,
                            aircraft=[self._acft(tr, plane)], lines=self._lines(tr, plane), rank=2,
                            event={"type": "AIRPORT", "subtype": ""})

    def _maybe_raise(self, tr: Track, ch: str, at: float, tid: str = "") -> dict | None:
        """tid: the transmission being read, the one that completes the story (the intel event's: #1070 review)."""
        st = self._story(tr, at)
        if st is None:
            return None
        rule, conf = st
        a = self._alert(tr, ch, at, rule, conf, list(tr.snippets))
        intel = self._intel()
        if intel:
            a.push = False                                # the intel airport pack pushes it (#1070)
        row = None
        lv = self._level_row()
        heard = [x or {} for x in (lv or {}).get("data", {}).get("aircraft") or []]     # (a found one aside, #1463)
        if lv is not None and not any(x.get("hex") and x.get("found") in (None, "tower") for x in heard) \
                and type_fits(lv["data"].get("alert_level", {}).get("type", ""), tr.type) is not False:
            row = self.alerts.add_to(lv["id"], a)            # 60 Control declared it first: the same story
        if row is None:
            try:
                row, new = self.alerts.raise_alert(a)
            except Exception as e:  # noqa: BLE001 - a pre-alert never stops the radio
                self.log(f"airport watch: {type(e).__name__}: {e}")
                return None
            if new:
                self.raised += 1
                self._poke("airport pre-alert (ATC)")     # a page may be coming: the county's feed polled now
            if new and a.push and self.on_pushed is not None and ((row or {}).get("data") or {}).get("pushed") is not None:
                try:
                    self.on_pushed([*(str(s.get("id") or "") for s in a.snippets), tid], at)
                except Exception as e:  # noqa: BLE001 - the pre-alert went out: never undone by the intel side
                    self.log(f"airport watch: on_pushed: {type(e).__name__}")
        if row is not None:
            tr.alert_id = row["id"]
            tr.where = tr.where or (Where(ch, ch, None, True, at) if ch else None)
            self.log(f"airport watch: {tr.callsign}: {rule} -> pre-alert #{row['id']} ({conf:.2f})")
        done = tid or (str(a.snippets[-1].get("id") or "") if a.snippets else "")
        if intel and self.to_intel is not None and done:
            try:                                          # the transmission that completed the story (never an older
                self.to_intel(done, a.aircraft[0] if a.aircraft else {})     # one of its words: #1070 review)
            except Exception as e:  # noqa: BLE001 - intel never stops the watch
                self.log(f"airport watch: intel: {type(e).__name__}")
        return row

    def _intel(self) -> bool:
        try:
            return self.prealerts() == "intel"
        except Exception as e:  # noqa: BLE001 - the switch unreadable: as before (this watch pushes)
            self.log(f"airport watch: prealerts switch: {type(e).__name__}")
            return False

    def _more(self, tr: Track, snip: dict, abn: bool, moved: bool) -> dict | None:
        """The aircraft of an open pre-alert heard again: the transmission added; escalated when abnormal."""
        st = self._story(tr, snip["at"]) if abn else None
        plane = next((p for p in self._planes() if tr.hex and p.get("hex") == tr.hex), {})
        if st is not None:
            a = self._alert(tr, snip["channel"], snip["at"], st[0], st[1], [snip])
        else:
            row = self._row(tr.alert_id)
            conf = float(row["confidence"]) if row else 0.5
            a = AirportAlert(source="atc", kind="abnormal", subject=f"acft:{tr.callsign}", title="", confidence=conf,
                             at=snip["at"], channel=snip["channel"], snippets=[snip], aircraft=[self._acft(tr, plane)],
                             lines=self._lines(tr, plane), rank=0)
        out = self.alerts.add_to(tr.alert_id, a)
        if out is None:
            tr.alert_id = None
            return None
        if moved and tr.where is not None:
            self.log(f"airport watch: {tr.callsign}: {tr.where.text()}")
        return out

    def _row(self, pid: int | None) -> dict | None:
        if pid is None:
            return None
        try:
            return self.alerts.get(pid)
        except Exception:  # noqa: BLE001
            return None

    # -- the Aircraft layer's pictures -----------------------------------------------------------------------------------

    def tick(self, planes: Sequence[dict] | None = None, now: float | None = None) -> None:
        """A new picture: the track's go-around; each open pre-alert's aircraft followed (kept open while it flies,
        ended when it lands at HPN or leaves the area)."""
        now = self.clock() if now is None else now
        planes = [p for p in (planes if planes is not None else self._planes()) if isinstance(p, dict)]
        with self._lock:
            self._observe(planes, now)
            for tr in list(self.tracks.values()):
                if tr.alert_id is None:
                    continue
                row = self._row(tr.alert_id)
                if row is None or row["status"] != "open":
                    tr.alert_id = None
                    continue
                p = next((x for x in planes if tr.hex and x.get("hex") == tr.hex), None)
                why = ""
                if p is not None:
                    tr.seen_at = now
                    d = p.get("dist")
                    tr.dist = d if isinstance(d, (int, float)) else tr.dist
                    on_ground = p.get("phase") == "ground" or p.get("alt") == "ground"
                    if on_ground and (tr.dist is None or tr.dist <= LANDED_NM):
                        why = "ADS-B: landed at HPN"
                    elif isinstance(d, (int, float)) and d > LEAVE_NM:
                        why = f"ADS-B: left the area ({d:g} NM out)"
                elif tr.hex and tr.seen_at is not None and now - tr.seen_at >= LOST_S \
                        and (tr.dist is None or tr.dist >= LEAVE_NEAR_NM):
                    why = "ADS-B: left the area (no longer received)"
                if why:
                    self._end(tr, why)
                elif p is not None:
                    self.alerts.update_id(tr.alert_id, lines=self._lines(tr, p), aircraft=[self._acft(tr, p)])

    def _end(self, tr: Track, why: str) -> None:
        if tr.alert_id is not None:
            self.alerts.end_id(tr.alert_id, why)
            self.log(f"airport watch: {tr.callsign}: {why}")
        self.tracks.pop(tr.key(), None)

    # -- 60 Control ----------------------------------------------------------------------------------------------------

    def handles_radio(self, channel: str, talkgroup) -> bool:
        if channel in self.airband:
            return False
        if talkgroup is not None:
            return talkgroup in self.fire_talkgroups
        return not self.fire_channels or channel in self.fire_channels

    def heard_radio(self, t: dict) -> dict | None:
        """One fire-radio transcript {id, channel, talkgroup, start, text}: an alert level declared, changed or canceled.
        A declaration is read before a cancel ("cancel the alert 1, upgrading to an alert level 2" is an upgrade). Not
        [atc] enabled's: 60 Control's alert levels are the fire radio's (that setting is the airband's). A re-run of a
        transmission (a re-transcription, Comms.record) replaces what it said before: the level is kept per
        transmission (_said), so a misheard higher first reading comes back down."""
        text = str(t.get("text") or "").strip()
        if not text or not self.handles_radio(str(t.get("channel") or ""), t.get("talkgroup")):
            return None
        at = float(t.get("start") or self.clock())
        tid = str(t.get("id") or "")
        norm = airport._norm(text)
        with self._lock:
            rerun = self._said.get(tid) if tid else None
            if other_airport(norm, self.airport_names):
                return self._reheard(rerun, t, text, at, None, False) if rerun else None
            cur = self._level_row()
            prev = int(((cur or {}).get("data", {}).get("alert_level") or {}).get("level") or 0)
            if rerun is None and self.clock() - at > STALE_S:     # a late clip: on the open one at most
                if cur is not None:
                    self.alerts.add_to(cur["id"], self._quiet(cur, self._snip(t, text, at, [])))
                return None
            ctx = has_context(norm)
            change = bool(CHANGE.search(norm))
            lv = levels(norm, loose=ctx)
            n = None
            car = CAR.search(norm)
            was = (cur or {}).get("data") or {}
            over = canceled(text, [(was.get("alert_level") or {}).get("type") or "",
                                   *((x or {}).get("callsign") or "" for x in was.get("aircraft") or []
                                     if (x or {}).get("found") in (None, "pick"))])     # (never a guess's, #1463)
            # "alert one is canceled, alert level three": raised, whatever else is canceled. "did they cancel alert level
            # two?", "alert level two has not been canceled": talk of a cancel, never a level
            up = _declared_levels(text, ctx)
            if up and max(up) > prev and not change and _CANCEL_WORDS.search(norm):
                change, lv, over = True, [max(up)], False
            talk = not change and not up and bool(_CANCEL_WORDS.search(norm)) and any(levels(c, loose=ctx) for c, _q in _clauses(text))
            if lv and not talk and (change or not CANCEL.search(norm) or (cur is not None and up and not over)):
                n = lv[-1] if change else lv[0]
                # with nothing about the airport in it: only a change of the open alert or its readback, said by the
                # car that declared it or by 60 Control ("alert level 2 heat advisory", "county alert two": never)
                was = ((cur or {}).get("data", {}).get("alert_level") or {})
                same = bool(t.get("dispatcher")) or (car is not None and car.group(1) == was.get("car")) or \
                    (bool(t.get("talker")) and t.get("talker") == was.get("talker"))
                if not ctx and not (cur is not None and same and (change or n == prev)):
                    n = None
            if rerun is not None:
                return self._reheard(rerun, t, text, at, n, change)
            if n is not None:
                d = {"level": n, **facts(norm), "drill": bool(DRILL.search(norm)),
                     "car": car.group(1) if car else "", "talker": str(t.get("talker") or "")}
                out = self._declared(t, text, at, d, change)
                self._remember(tid, out, n, change, at)
                return out
            if over and ((cur is not None and lv and lv[0] == prev)
                         or CANCEL_CONTEXT.search(norm) or airport._TYPES.search(norm)):
                return self._cancel(t, text, at)
            return None

    def standby(self, label: str, ref: str, text: str, at: float, push: bool = True) -> dict | None:
        """The county's event or a page for an HPN Alert 1 (sources.py, Cad.from_monitor): never an incident (the
        department: Alert 1 is a standby). It is the Alert 1 pre-alert: added to the open one (or the open alert of a
        higher level), else the standby pre-alert raised from it. push=False (the county's feed: its details stay in
        the CAD): never pushed nor polled for; 60 Control's own declaration of it pushes later."""
        norm = airport._norm(text)
        with self._lock:
            t = {"id": "", "channel": label, "start": at, "text": text}
            d = {"level": 1, **facts(norm), "drill": bool(DRILL.search(norm)), "car": "", "talker": ""}
            out = self._declared(t, text, at, d, push=push)
            self._remember(f"{label}:{ref}", out, 1, False, at)
            return out

    def _remember(self, tid: str, row: dict | None, n: int, change: bool, at: float) -> None:
        if tid and row is not None:
            self._said[tid] = {"row": row["id"], "level": n, "change": change, "at": at, "seen": self.clock()}
        if len(self._said) > 200:
            now = self.clock()
            for k in [k for k, v in self._said.items() if now - v["seen"] > LEVEL_KEEP_S]:
                del self._said[k]

    def _row_level(self, rid: int) -> int | None:
        """The alert level its transmissions say, in order: the first; then a change sets it, a repeat never lowers it."""
        lvl = None
        for e in sorted((e for e in self._said.values() if e["row"] == rid and e["level"]), key=lambda e: e["at"]):
            lvl = e["level"] if lvl is None or e["change"] else max(lvl, e["level"])
        return lvl

    def _reheard(self, e: dict, t: dict, text: str, at: float, n: int | None, change: bool) -> dict | None:
        """A re-run of a transmission this watch read before (e): its corrected text on the pre-alert, and when the level
        it says changed, the alert's level from its transmissions as they read now (up or down); an incident the
        misheard level made alone is taken back (Alert 1: never an incident)."""
        row = self._row(e["row"])
        if row is None:
            return None
        snip = self._snip(t, text, at, [f"alert level {n}"] if n else [])
        if row["status"] == "open":
            self.alerts.add_to(row["id"], self._quiet(row, snip))
        if n == e["level"] and change == e["change"]:
            return self._row(row["id"])
        e.update(level=n, change=change, seen=self.clock())
        was = row["data"].get("alert_level") or {}
        p = int(was.get("level") or 0)
        lv = self._row_level(row["id"])
        if lv is None:                                   # never an alert level after all
            if row["status"] == "open" and row["source"] == "radio":
                self._unmake(row, "re-heard: no alert level in it")
                return self.alerts.end_id(row["id"], "re-heard: no alert level in it")
            return self._row(row["id"])
        if lv == p:
            return self._row(row["id"])
        d = dict(was, level=lv)
        title = level_title(d)
        hm = datetime.fromtimestamp(at, TZ).strftime("%H:%M")
        line = ["Alert", f"re-heard: Alert {p} → {lv} {hm} · {str(t.get('channel') or '60 Control')}"]
        if row["status"] == "open":
            lines = [x for x in (row["data"].get("lines") or []) if x[0] != "Alert"] + [line]
            self.alerts.update_id(row["id"], title=title, lines=lines, data={
                "alert_level": d, "event": {"type": airport.TYPE, "subtype": airport.ALERTS.get(str(lv), "")}})
            if lv > p:
                self._escalated(row["id"], lv)
        out = self._row(row["id"]) or row
        self.log(f"airport watch: re-heard: {title} (pre-alert #{out['id']})")
        if out.get("incident_id"):
            if lv in self.incident_levels or not (out["status"] == "open" and self._unmake(out, f"re-heard as Alert {lv}")):
                self._incident(out, d, title, text, at)
        elif out["status"] == "open" and lv in self.incident_levels and not d.get("drill"):
            self._incident(out, d, title, text, at)
        return self._row(row["id"])

    def _unmake(self, row: dict, why: str) -> bool:
        """The queued incident this open pre-alert's level made, taken back (dismissed, the pre-alert off it): only one
        it made alone (ALERT_SOURCE, its source_ref), no county event or page on it, nobody has worked on it."""
        from sizeup.cad.sources import ALERT_SOURCE
        iid = row.get("incident_id")
        if not iid or self.store is None:
            return False
        try:
            inc = self.store.incident(iid)
            if inc["status"] != "queued" or inc["source"] != ALERT_SOURCE \
                    or (inc["source_ref"] or "").split(":")[:2] != ["alert-level", str(row["id"])] \
                    or self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? LIMIT 1", (iid,)) \
                    or self.cad.sources._touched_page(iid, inc["source_ref"]):
                return False
            self.store.dismiss(iid, operator="60 Control radio", reason=why)
            with self.store.tx() as db:
                db.execute("UPDATE airport_alerts SET incident_id = NULL WHERE id = ?", (row["id"],))
            fresh = self._row(row["id"])
            if fresh is not None and fresh["status"] == "open":
                self.alerts.update_id(row["id"], lines=[x for x in (fresh["data"].get("lines") or []) if x[0] != "Event"])
            self.log(f"airport watch: event {iid} dismissed ({why})")
            return True
        except Exception as e:  # noqa: BLE001 - the pre-alert stays
            self.log(f"airport watch: {why}: {type(e).__name__}: {e}")
            return False

    def _escalated(self, pid: int, n: int) -> bool:
        """It is an alert now, or a higher one: pushed again at the top priority and the county's feed polled at once
        (Sources.poke). Not again for a level already pushed within REPUSH_S (1 -> 2 -> 1 -> 2: one push, one poll)."""
        row = self._row(pid)
        if row is None:
            return False
        al = row["data"].get("alert_level") or {}
        now = self.clock()
        top, last = int(al.get("top") or 0), float(al.get("pushed_at") or 0.0)
        if n <= top and now - last < REPUSH_S:
            return False
        if row["status"] == "open":
            self.alerts.update_id(pid, data={"alert_level": dict(al, top=max(top, n), pushed_at=now)})
            self.alerts.repush(pid)
        self._poke(f"airport alert level {n}")
        return True

    def _quiet(self, row: dict, snip: dict) -> AirportAlert:
        return AirportAlert(source="radio", kind="alert_level", subject="alert-level", title="",
                            confidence=float(row["confidence"]), at=snip["at"], snippets=[dict(snip, context=True)], rank=0)

    def _level_row(self) -> dict | None:
        for r in self.alerts.open_rows(LEVEL_KEEP_S):
            if r["data"].get("alert_level"):
                return r
        return None

    def _tower_row(self, d: dict) -> dict | None:
        """The open tower / ADS-B pre-alert about an aircraft that this declaration is about: the only one, or the
        only one whose type fits."""
        rows = [r for r in self.alerts.open_rows(ATTACH_S) if r["source"] in ("atc", "adsb")
                and any(not (x or {}).get("found") for x in r["data"].get("aircraft") or [])]
        if not rows:
            return None
        fits = [r for r in rows if any(type_fits(d.get("type", ""), (x or {}).get("type", "")) for x in r["data"]["aircraft"])]
        if len(fits) == 1:
            return fits[0]
        ok = [r for r in rows if not any(type_fits(d.get("type", ""), (x or {}).get("type", "")) is False
                                         for x in r["data"]["aircraft"])]
        return ok[0] if len(ok) == 1 else None

    def _snip(self, t: dict, text: str, at: float, hits: list[str]) -> dict:
        ch = str(t.get("channel") or "")
        return {"id": str(t.get("id") or ""), "at": at, "channel": ch, "text": text[:400], "hits": hits, "context": False}

    def _declared(self, t: dict, text: str, at: float, d: dict, change: bool = False, push: bool = True) -> dict | None:
        """An alert level said: a new pre-alert, the tower's taking it, a readback (nothing new), or a change of level
        (up: escalated, pushed again, an incident at the levels that make one; down: the title and the incident's
        subtype follow, nothing closed)."""
        snip = self._snip(t, text, at, [f"alert level {d['level']}"])
        cur = self._level_row()
        prev = (cur or {}).get("data", {}).get("alert_level") or {}
        p = int(prev.get("level") or 0)
        if cur is not None:
            # a readback or a repeat: the facts said before stand where this one says none
            d = {k: (v if v not in ("", None) else prev.get(k, v)) for k, v in d.items()}
            d["drill"] = bool(prev.get("drill") or d.get("drill"))
            d.update({k: prev[k] for k in ("top", "pushed_at") if k in prev})     # what was pushed (_escalated)
            if not change:
                d["level"] = max(int(d["level"]), p)
        target = cur or self._tower_row(d)
        if target is not None and not d.get("type"):     # the type the tower's aircraft has on ADS-B
            d["type"] = next((x.get("type") for x in target["data"].get("aircraft") or []          # (never one found on
                              if (x or {}).get("type") and not x.get("found")), "")               # ADS-B for it, #1463)
        n = int(d["level"])
        title = level_title(d)
        hm = datetime.fromtimestamp(at, TZ).strftime("%H:%M")
        said = f"Alert {p} → {n}" if p and p != n else "declared"
        line = ["Alert", f"{said} {hm} · {str(t.get('channel') or '60 Control')}" + (" · DRILL" if d.get("drill") else "")]
        a = AirportAlert(source="radio", kind="alert_level", subject="alert-level", title=title,
                         detail=f"60 Control: alert level {n}", confidence=1.0, at=at, channel=str(t.get("channel") or ""),
                         snippets=[snip], rank=4 + n, limit=False, drill=bool(d.get("drill")),
                         event={"type": "AIRPORT", "subtype": airport.ALERTS.get(str(n), "")})
        if target is not None:
            if p == n and cur is not None:               # a readback, a repeat: added, nothing else
                out = self.alerts.add_to(target["id"], self._quiet(target, dict(snip, context=False)))
                if push and out is not None and not prev.get("pushed_at"):
                    self._escalated(out["id"], n)        # first said on the radio (the feed's came quietly): pushed
                return out
            a.lines = [x for x in (target["data"].get("lines") or []) if x[0] not in ("Alert", "Status")] + [line]
            out = self.alerts.add_to(target["id"], a)
            if out is None:
                return None
            out = self.alerts.update_id(out["id"], title=title, data={"alert_level": d, "event": a.event}) or out
            if n > p and push:
                self._escalated(out["id"], n)            # it is an alert now (or a higher one): pushed again, polled
        else:
            took = self._taken_level(d, title, text, at, change)
            if took is not None:                          # a person accepted it already: its event follows
                return took
            a.lines, a.push = [line], False               # pushed below, once its level is on it (the top priority)
            out, _new = self.alerts.raise_alert(a)
            if out is None:
                return None
            out = self.alerts.update_id(out["id"], data={"alert_level": d}) or out
            if push:
                self._escalated(out["id"], n)             # raised with its level: pushed at the top priority, polled
        out = self.alerts.get(out["id"])
        self.log(f"airport watch: {title} (pre-alert #{out['id']})")
        if out.get("incident_id"):                        # its event follows the level, up or down (never closed)
            out = self._incident(out, d, title, text, at) or out
        elif n > p and n in self.incident_levels and not d.get("drill"):
            out = self._incident(out, d, title, text, at) or out
        return out

    def _poke(self, why: str) -> None:
        """The county's feed polled now (#297's trigger: the station's sources_poll_now), so its event comes at once."""
        try:
            self.cad.sources.poke(why)
        except Exception as e:  # noqa: BLE001 - never in the way
            self.log(f"airport watch: poll now: {type(e).__name__}")

    def _open_event(self, at: float, aircraft: str = "") -> dict | None:
        """The open Airport incident the county's feed or a page (or a person, from a pre-alert) made for this call
        already: the alert level is that one's, never a second incident. The same call only: an alert already (subtype
        ALERT-*) made within ALERT_WINDOW_S of the declaration, or one not typed further ('') within SAME_CALL_S, with no
        alert level on it yet (an unrelated Airport call, a fuel spill 18 min before, is another call). Not one an
        earlier alert level made (after a cancel, a new declaration is a new alert), nor one for another aircraft than the
        declaration names (#380: a type or a tail both said and different; Sources.other_aircraft)."""
        from sizeup.cad.sources import ALERT_SOURCE, ALERT_WINDOW_S, FEED_SOURCE, PAGE_SOURCE, SAME_CALL_S
        from sizeup.cad.store import OPEN
        alerts = tuple(airport.ALERTS.values())
        rows = self.store.q(
            f"SELECT * FROM incidents i WHERE i.type = ? AND i.status IN ({','.join('?' * len(OPEN))}) AND i.source != ? "
            f"AND ((i.subtype IN ({','.join('?' * len(alerts))}) AND i.created_at BETWEEN ? AND ?) "
            "OR (i.subtype = '' AND i.created_at BETWEEN ? AND ?)) "
            "AND (i.source IN (?, ?) OR EXISTS (SELECT 1 FROM airport_alerts a WHERE a.incident_id = i.id)) "
            "AND NOT EXISTS (SELECT 1 FROM airport_alerts a WHERE a.incident_id = i.id AND a.data LIKE '%\"alert_level\"%') "
            "ORDER BY i.created_at DESC",
            (airport.TYPE, *OPEN, ALERT_SOURCE, *alerts, at - ALERT_WINDOW_S, at + ALERT_WINDOW_S,
             at - SAME_CALL_S, at + SAME_CALL_S, FEED_SOURCE, PAGE_SOURCE))
        return next((r for r in rows if not self.cad.sources.other_aircraft(r, aircraft)), None)

    def _incident(self, row: dict, d: dict, title: str, text: str, at: float) -> dict | None:
        """An alert level PCFD responds to ([atc] alert_level_incident, Alert 2 and 3 by default): a queued Airport incident
        at the airport (never dispatched), the pre-alert on it and still shown. One already made: its subtype raised and a
        line on its timeline. One the county's feed or a page made for it already (_open_event): that one (one incident,
        whichever came first). The county's event or the page attaches to it when it comes (Sources.alert_incident); in
        60 Control mode the county's event makes it a tracked incident (sizeup/cad/automode.py)."""
        cad, sub = self.cad, airport.ALERTS.get(str(d["level"]), "")
        try:
            if row.get("incident_id"):
                inc = cad.store.incident(row["incident_id"])
                if inc["status"] in ("queued", "pending", "active") and inc["subtype"] != sub \
                        and not cad.sources._has_feed(inc["id"]):    # the county's fields win
                    cad.store.update_incident(inc["id"], {"subtype": sub}, "60 Control radio")
                with cad.store.tx() as db:
                    cad.store._event(db, inc["id"], "prealert", f"60 Control: {title.removeprefix('HPN ')}: “{text[:200]}”", at=at)
                return self.alerts.get(row["id"])
            inc = self._open_event(at, d.get("type") or "")
            if inc is not None:                           # the county's event or the page came first: that one
                iid = inc["id"]
                if inc["subtype"] in ("", *airport.ALERTS.values()) and inc["subtype"] != sub and not cad.sources._has_feed(iid):
                    cad.store.update_incident(iid, {"subtype": sub}, "60 Control radio")
                with cad.store.tx() as db:
                    cad.store._event(db, iid, "prealert", f"60 Control: {title.removeprefix('HPN ')}: “{text[:200]}”", at=at)
                self.alerts._link([row["id"]], iid, inc.get("number") or "")
                state = "queued · not dispatched" if inc["status"] == "queued" else inc["status"]
                lines = [x for x in (row["data"].get("lines") or []) if x[0] != "Event"] + [
                    ["Event", f"{inc.get('number') or f'event {iid}'} · {state}"]]
                self.alerts.update_id(row["id"], lines=lines)
                self.log(f"airport watch: {title}: on event {iid} ({inc['source']})")
                return self.alerts.get(row["id"])
            from sizeup.cad.airport_alerts import remarks
            f = {"type": airport.TYPE, "subtype": sub, "received_via": "RADIO", "emergency": True,
                 "remarks": remarks(row)[:4000], "acft_runway": d.get("runway") or ""}
            if d.get("type"):
                f["acft_type"] = d["type"][:60]
            if d.get("problem"):
                f["acft_nature"] = d["problem"][:60]
            airport.default_location(f)
            from sizeup.cad.sources import ALERT_SOURCE
            ref = f"alert-level:{row['id']}"
            if cad.store.by_source_ref(ref) is not None:   # one a re-run took back (_unmake): another
                ref = f"{ref}:{int(self.clock())}"
            iid = cad.store.create_incident(**f, source=ALERT_SOURCE, source_ref=ref, status="queued")
            inc = cad.store.incident(iid)
            with cad.store.tx() as db:
                cad.store._event(db, iid, "prealert", f"60 Control: {title.removeprefix('HPN ')}: “{text[:200]}” · queued, "
                                 "not dispatched", at=at)
            self.alerts._link([row["id"]], iid, inc.get("number") or "")
            lines = [x for x in (row["data"].get("lines") or []) if x[0] != "Event"] + [["Event", "queued · not dispatched"]]
            self.alerts.update_id(row["id"], lines=lines)
            cad._prealert_match(inc)
            self.log(f"airport watch: {title}: event {iid} queued")
            return self.alerts.get(row["id"])
        except Exception as e:  # noqa: BLE001 - the pre-alert stays
            self.log(f"airport watch: alert level {d['level']}: no event ({type(e).__name__}: {e})")
            return None

    def _taken_level(self, d: dict, title: str, text: str, at: float, change: bool = False) -> dict | None:
        """The alert level's pre-alert a person accepted (or that expired), its event still open: this level is that
        event's (subtype, a line), not a second one. For the same aircraft (type); with no type said, a repeat of its
        level (or a change said) within MATCH_WINDOW_S of the last word on it ("alert level 2 at the airport, runway 34"
        again after Accept). An ended (canceled) one never: a declaration after a cancel is a new alert."""
        from sizeup.cad.sources import MATCH_WINDOW_S
        if self.store is None:
            return None
        now = self.clock()
        for r in self.store.q("SELECT a.id FROM airport_alerts a JOIN incidents i ON i.id = a.incident_id WHERE "
                              "a.status IN ('accepted', 'expired') AND a.data LIKE '%\"alert_level\"%' AND a.updated_at >= ? "
                              "AND i.status IN ('queued', 'pending', 'active') ORDER BY a.id DESC",
                              (now - LEVEL_KEEP_S,)):
            row = self.alerts.get(r["id"])
            was = row["data"].get("alert_level") or {}
            if d.get("type"):
                types = [was.get("type", "")] + [(x or {}).get("type", "") for x in row["data"].get("aircraft") or []
                                                 if (x or {}).get("found") in (None, "tower")]      # (#1463: not one found)
                if not any(t and (t.lower() == d["type"].lower() or type_fits(d["type"], t) or type_fits(t, d["type"]))
                           for t in types):
                    continue
            else:
                last = max(float(row.get("updated_at") or 0), float(row.get("outcome_at") or 0))
                if now - last > MATCH_WINDOW_S or not (change or int(d["level"]) == int(was.get("level") or 0)):
                    continue
            inc = self.store.incident(row["incident_id"])
            if int(d["level"]) in self.incident_levels or inc["subtype"] in airport.ALERTS.values():
                self._incident(row, d, title, text, at)
            return self.alerts.get(r["id"])
        return None

    def _cancel(self, t: dict, text: str, at: float) -> dict | None:
        """"Alert canceled", "landed without incident", "down safely": the alert level's pre-alert (or, with none, the
        only open tower pre-alert this watch follows) ended; an event it made gets a line on its timeline, never
        closed by this (a person, or the county's in service, closes it)."""
        row = self._level_row()
        if row is None:
            open_ids = [tr.alert_id for tr in self.tracks.values() if tr.alert_id is not None]
            rows = [r for r in (self._row(i) for i in open_ids) if r and r["status"] == "open"]
            row = rows[0] if len(rows) == 1 else None
        if row is None:
            return self._cancel_event(t, text, at)
        snip = self._snip(t, text, at, ["canceled"])
        self.alerts.add_to(row["id"], AirportAlert(source="radio", kind="alert_level", subject="alert-level", title="",
                                                   confidence=float(row["confidence"]), at=at, snippets=[snip], rank=0))
        out = self.alerts.end_id(row["id"], f"60 Control: {text[:120]}")
        if row.get("incident_id"):
            self._note(row["incident_id"], text, at)
        for tr in [x for x in self.tracks.values() if x.alert_id == row["id"]]:
            self.tracks.pop(tr.key(), None)
        return out

    def _note(self, iid: int, text: str, at: float) -> None:
        with self.store.tx() as db:
            self.store._event(db, iid, "prealert", f"60 Control: “{text[:200]}” · not closed by this", at=at)
        self.log(f"airport watch: event {iid}: alert canceled noted (left open)")

    def _cancel_event(self, t: dict, text: str, at: float) -> dict | None:
        """An alert level's pre-alert a person already accepted (its event open): the cancel is a line on the event."""
        if self.store is None:
            return None
        r = self.store.one("SELECT a.incident_id FROM airport_alerts a JOIN incidents i ON i.id = a.incident_id "
                           "WHERE a.status = 'accepted' AND a.data LIKE '%\"alert_level\"%' AND a.updated_at >= ? AND "
                           "i.status IN ('queued', 'pending', 'active') ORDER BY a.id DESC LIMIT 1",
                           (self.clock() - LEVEL_KEEP_S,))
        if r is not None:
            self._note(r["incident_id"], text, at)
        return None

    def state(self) -> dict:
        return {"tracks": len(self.tracks), "following": sum(1 for t in self.tracks.values() if t.alert_id is not None),
                "raised": self.raised}
