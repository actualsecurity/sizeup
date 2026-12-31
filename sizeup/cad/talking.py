"""A rig of ours that talks with 60 Control after the page is Responding, also when speech-to-text didn't understand it
(#1614), beside automode.py: 60 Control mode, tracked calls, its own switch (Settings > Dispatch, on by default).

judge() decides, over plain values (Line, Rig, Call): a replay over past calls calls it with nothing else.

    exchange the rig's own radio (surely one rig's: the `rig` column names it alone), and 60 Control answers it within
             ANSWER_S with no other radio between, or called it by name up to CALL_S before. No words at all still
             counts; a transcript still to come is waited for (PENDING_S)
    not      said before the page (a call without one: before it began) or before the rig was last released; a line that
             names only other units. Nothing once that exchange, or a line before it, says something else: the rig's own
             words (on location, returning, in service, holding, a question, ...), or anybody telling it, or all units,
             to hold, stay, cancel or go back; nor when 60 Control holds or cancels within it; nor once the rig itself
             says it is not going. Anything said later keeps its own path (a rig that arrived never goes back to
             Dispatched)
    window   the first exchange up to AUTO_S after the rig was on the call (a rig added later: its earlier ones count):
             Responding. After that, up to ASK_S more: asked. The known responding times are nearly all inside 10 minutes
    call     the place it, or 60 Control in the same exchange, names (address, place, street, cross street); else the
             only call the rig is on; else the county's list; else asked, one tap on each call. A place on a call it
             isn't on: nothing
    words    words understood before the rig was on the call (responding, on location, staging) are taken then, at the
             time they were said; after that they are statushints.py's own

A rig gets onto a call in many ways (the county's list, the radio, the full department rule, a person), its radio may
be named later and its text may come later, so sweep() looks at every rig of ours on an open call again from the stored
rows: done once (auto_talking, by assignment), and a restart loses nothing. It also puts the rig's exchanges since the
page on the call's radio log.

On scene (its own switch) is the second step, over plain values too: judge_onscene(). A rig that is Responding and has a
further exchange of its own, not before half the drive to the call has passed (Reach: the maps' road estimate, or a live
fix), goes On scene at the time it spoke, unconfirmed; a live fix at the call with the exchange: confirmed. A fix alone
sets nothing here (#1642). An unconfirmed On scene is asked about, not kept, by a release of "all other units", and is
no first-on-scene time in the reports.

The status is unconfirmed until the rig's words or 60 Control's say responding, the county's list does, a person sets
it or its place does; the mark then goes quietly. A late or corrected text that says the exchange wasn't that takes it
back first (yield_(), before the words are read), so they apply to a Dispatched rig whichever arrived first. A person's change stays,
and their undo holds.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from sizeup import sourcekeys, stt_correct
from sizeup.cad import eta, mapview
from sizeup.cad.autorelease import unit_key
from sizeup.cad.comms import WAITING
from sizeup.cad.oos import cause as oos_cause
from sizeup.cad.radiolog import PLACE_STOP, WORD, _ordered, _seq, _tokens, address_hit, place_hit
from sizeup.cad.sources import ABBR, INTERSECTION, NOISE, PAGING, SUFFIXES, _street, match_address, street_part
from sizeup.cad.statushints import QUESTION_START, SENTENCE, Phrases, _hms
from sizeup.cad.store import PERSON, CadError, OosLocked, assumed
from sizeup.geo.houserange import same_number

ANSWER_S = 20.0             # 60 Control's answer starts within this of the end of the rig's words
CALL_S = 30.0               # ... or it called the rig by name this long before them
AUTO_S = 600.0              # said up to this long after the rig was on the call: Responding by itself
ASK_S = 1200.0              # ... and this much longer: asked
PENDING_S = 90.0            # a transcript still to come is waited for this long
REPEAT_S = 30.0             # on scene: an exchange this soon after responding is the same report again
TOO_EARLY = 0.5             # ... and one before this much of the expected drive is no arrival (measured, #1643)
LATEST_S = 1800.0           # ... nor one this long after responding
AT_M = 150.0                # a live fix this near the call: there
FAR_M = 250.0               # ... farther than this: not there
FIX_NEAR_S = 60.0           # ... and it counts only for words said this near its time
ASSUMED_S = 1200.0          # an assumed rig may be going to any call opened this long before it spoke
KIND = "responding?"
REF = "talk:"
SCENE_REF = "talk-scene:"   # an "on scene?" question's
OP = "Radio · auto"
GOING = ("enroute", "onscene", "staging")


# what a rig's own understood words may say beside responding: then it isn't ours to judge
_THERE = re.compile(r"(?<![\w'])(?:on[\s-](?:the\s+)?(?:location|scene)|at[\s-](?:the\s+)?(?:location|scene)|arriv\w+)"
                    r"(?![\w'])", re.I)
_ASKS = re.compile(r"\?|(?<![\w'])(?:what(?:'s| is)?|where|say again|confirm|advise)(?![\w'])", re.I)
# the rig's own "location" that is about its arrival, not a question, another place or the way there
_LOCATION = re.compile(r"(?<![\w'])location(?![\w'])(?!\s*\?)(?!\s+of(?![\w']))", re.I)
_NOT_ARRIVED = re.compile(r"(?<![\w'])(?:(?:your|what(?:'s| is)?|which|where)\s+(?:is\s+)?(?:the\s+)?location|"
                          r"to\s+(?:the|that|this|your)\s+location|(?:once|when|until)\s+(?:\w+\s+){0,3}location)"
                          r"(?![\w'])", re.I)
_OTHER = re.compile(r"(?<![\w'])(?:not|negative|unable|cannot|can't|won't|cancel\w*|disregard|hold|holding|stay\w*|"
                    r"remain\w*|stand(?:ing)?[\s-]?by|return\w*|(?:in|out\s+of)[\s-]+service|available|quarters|clear|"
                    r"staging|staged|"
                    r"command|radio\s+check|test(?:ing)?)(?![\w'])", re.I)
# said to a rig, or of it, by anybody: it stays, is cancelled or goes back
_STOP = re.compile(r"(?<![\w'])(?:hold|holding|stay\w*|remain\w*|stand(?:ing)?[\s-]?by|cancel\w*|disregard|"
                   r"not\s+(?:needed|required)|(?:go|head|get|be)\s+back|return\w*|released|in[\s-]+service|"
                   r"in\s+quarters)(?![\w'])", re.I)
# 60 Control to the rig within its own exchange, named or not: it isn't going
_HELD = re.compile(r"(?<![\w'])(?:hold|holding|stay\w*|remain(?:s|ing)?(?!\s+(?:units|companies|apparatus))|"
                   r"stand(?:ing)?[\s-]?by|cancel\w*|disregard)(?![\w'])", re.I)
# the rig's own plain "not going", when the same words are not about where it is or being back in service
_REFUSES = re.compile(r"(?<![\w'])(?:not|negative|unable|cannot|can't|won't|cancel\w*)(?![\w'])", re.I)
_PLACED = re.compile(r"(?<![\w'])(?:location|scene|service)(?![\w'])", re.I)
# ... and only when they are about going: one of these within a few words of them ...
_GOES = re.compile(r"(?<![\w'])(?:respond\w*|going|en[\s-]?route|crew\w*|staff\w*|driver\w*|man[\s-]?power|available)"
                   r"(?![\w'])", re.I)
_NEAR = 5
_CANCEL = re.compile(r"(?<![\w'])cancel\w*", re.I)
# going back in service: no arrival, and no going. (60 Control's "Service <time>" too)
_IN_SERVICE = re.compile(r"(?<![\w'])(?:in|out\s+of)[\s-]+service(?![\w'])", re.I)
_SERVICE = re.compile(r"(?<![\w'])service(?![\w'])", re.I)
_AT_SCENE = re.compile(r"(?<![\w'])(?:location|scene)(?![\w'])", re.I)
_ALL = re.compile(r"(?<![\w'])(?:all\s+(?:the\s+)?(?:(?:other|remaining)\s+)?(?:units|companies|apparatus)|"
                  r"(?:other|remaining)\s+(?:units|companies)|all\s+others|every(?:one|body))(?![\w'])", re.I)
# words of a place's name that name no place by themselves
_GENERIC = frozenset(w for p in PLACE_STOP for w in p.split()) | frozenset(
    "apartments apartment apts inc llc corp co company the of and at restaurant deli store market shop plaza church "
    "center centre home care club bank office offices auto gardens garden court manor towers tower".split())
_DIRECTIONS = frozenset(("n", "s", "e", "w", "north", "south", "east", "west"))


@dataclass(frozen=True)
class Line:
    """One transmission on a fire channel."""
    id: str
    at: float
    end: float
    channel: str                      # one key per channel or talkgroup
    rigs: tuple[str, ...] = ()        # the unit codes of its radio
    control: bool = False             # 60 Control's words
    text: str = ""
    pending: bool = False             # its transcript is still to come


@dataclass(frozen=True)
class Rig:
    """A Dispatched rig of ours on an open call."""
    code: str
    call: int                         # the call it is on
    since: float                      # nothing before this counts: the call's page, or its last release
    put_at: float                     # when it was on the call (its dispatch there, or later)
    assumed: bool = False             # only by the full department rule


@dataclass(frozen=True)
class Call:
    id: int
    at: float                         # its page, else when it began
    address: str = ""
    place: str = ""
    place_address: str = ""
    cross_street: str = ""
    listed: frozenset = frozenset()   # the unit codes the county's reports list


@dataclass(frozen=True)
class Verdict:
    action: str                       # "respond" (words not understood) | "words" (understood) | "ask"
    calls: tuple[int, ...]
    at: float                         # when it was said
    line: str                         # the transmission
    intent: str = "enroute"           # "words": enroute | onscene | staging
    said: str = ""                    # "words": the sentence


# -- the words ---------------------------------------------------------------------------------------------------------


@lru_cache(maxsize=4096)                  # (every rig on every open call reads the same lines, on every sweep)
def _parse(phrases: Phrases, said: str, talker: str, control: bool) -> tuple[frozenset, tuple, tuple, str]:
    text = phrases.repair(said, talker, lambda c: True, control, lambda c: True)[0]
    return (frozenset(c for _, _, c in phrases.named(text)), tuple(phrases.find(text)),
            tuple(phrases.cleared(text)) if control else (), text)


def _read(line: Line, code: str, phrases: Phrases) -> tuple[frozenset, list, str]:
    """(the units it names, what it says of this rig: [Found], the text as read)."""
    talker = line.rigs[0] if not line.control and len(line.rigs) == 1 else ""
    named, all_, cleared, text = _parse(phrases, line.text, talker, line.control)
    found = [f for f in all_ if (code in f.units) or (not f.units and talker == code)]
    return named, found + [f for f in cleared if code in f.units], text


def says_otherwise(lines: Sequence[Line], code: str, phrases: Phrases, there: bool = False) -> str:
    """The id of a line whose words say the rig isn't simply going, else "". there: on location is no such word."""
    for x in lines:
        if not x.text.strip():
            continue
        named, found, text = _read(x, code, phrases)
        own = not x.control and x.rigs == (code,)
        if own and (not named or code in named):
            fine = ("enroute", "onscene") if there else ("enroute",)
            if any(f.intent not in fine for f in found) or "?" in text or _OTHER.search(text) \
                    or (not there and _THERE.search(text)) \
                    or any(QUESTION_START.match(s) for s in SENTENCE.findall(text)):
                return x.id
        for sentence in SENTENCE.findall(text):
            if not _STOP.search(sentence):
                continue
            said = {c for _, _, c in phrases.named(sentence)}
            if code in said or _ALL.search(sentence):
                return x.id
    return ""


def _not_coming(sentence: str, code: str) -> bool:
    """A refusal word about going, or a cancel of itself ("cancel 14", "we're cancelled")."""
    number = re.sub(r"\D", "", code)
    for m in _CANCEL.finditer(sentence):
        before, after = sentence[:m.start()].lower(), sentence[m.end():].lower().strip(" .,!")
        if not after or re.match(rf"(?:us\b|(?:\w+\s+){{0,2}}{number}\b)", after) \
                or re.search(r"\b(?:we're|we are|i'm|i am|we've been|we were)\s+(?:been\s+|being\s+)?$", before):
            return True
    words = sentence.split()
    text = " ".join(words)
    refusals = [len(text[:m.start()].split()) for m in _REFUSES.finditer(text) if not m.group().lower().startswith("cancel")]
    goes = [len(text[:m.start()].split()) for m in _GOES.finditer(text)]
    return any(abs(a - b) <= _NEAR for a in refusals for b in goes)


def back_in_service(x: Line, with_it: Sequence[Line]) -> bool:
    """The rig's words, or 60 Control's answer to them, are about going back in service."""
    if _IN_SERVICE.search(x.text) or (_SERVICE.search(x.text) and not _AT_SCENE.search(x.text)):
        return True
    return any(y.control and y.at >= x.at and _SERVICE.search(y.text) and not _AT_SCENE.search(y.text) for y in with_it)


def refuses(lines: Sequence[Line], code: str, phrases: Phrases) -> str:
    """The id of the rig's own line that says it isn't going, else ""."""
    for x in lines:
        if not x.control and x.rigs == (code,) and x.text.strip():
            named, _, text = _read(x, code, phrases)
            if (not named or code in named) and not _PLACED.search(text) \
                    and any(_not_coming(s, code) for s in SENTENCE.findall(text)):
                return x.id
    return ""


def says_located(x: Line, code: str, phrases: Phrases) -> bool:
    """The rig's own words put it on location, however garbled the rest ("six points on location"): no other unit of
    ours named, no question, no refusal, nothing else understood."""
    if x.control or x.rigs != (code,) or not x.text.strip():
        return False
    named, found, text = _read(x, code, phrases)
    return bool(_LOCATION.search(text)) and not (named - {code}) and not _NOT_ARRIVED.search(text) \
        and not _REFUSES.search(text) and not _IN_SERVICE.search(text) and "?" not in text and not any(f.intent != "onscene" for f in found)


def not_going(x: Line, with_it: Sequence[Line], lines: Sequence[Line], code: str, phrases: Phrases) -> bool:
    """Whether that exchange of the rig's can't be read as it going: it or a line before it says otherwise, 60 Control
    holds or cancels it within it, or the rig itself refuses, then or since. Anything else said later keeps its own
    path and leaves Responding as it is."""
    cut = max(y.at for y in (x, *with_it))
    return bool(says_otherwise([y for y in lines if y.at <= cut], code, phrases)
                or any(y.control and _HELD.search(y.text) for y in with_it)
                or back_in_service(x, with_it)
                or refuses([y for y in lines if y.at > cut], code, phrases))


def exchanges(lines: Sequence[Line], code: str, phrases: Phrases) -> list[tuple[Line, tuple[Line, ...]]]:
    """[(the rig's line, 60 Control's lines with it)], in order. lines: by time."""
    out = []
    for i, x in enumerate(lines):
        if x.control or x.rigs != (code,):
            continue
        named = _read(x, code, phrases)[0]
        if named and code not in named:
            continue                                    # another unit's name from that radio
        with_it = []
        for y in reversed(lines[:i]):                   # it had called the rig
            if y.channel != x.channel:
                continue
            if x.at - y.at > CALL_S:
                break
            if y.control:
                if code in _read(y, code, phrases)[0]:
                    with_it.append(y)
                break
            if y.rigs != (code,):
                break
        for y in lines[i + 1:]:                         # or answers it
            if y.channel != x.channel:
                continue
            if y.at > x.end + ANSWER_S:
                break
            if y.control:
                said = _read(y, code, phrases)[0]
                if not said or code in said:
                    with_it.append(y)
                break
            if y.rigs != (code,):
                break
        if with_it:
            out.append((x, tuple(with_it)))
    return out


# -- which call --------------------------------------------------------------------------------------------------------


def _streets(call: Call):
    """(name words, suffix, directions before it) of each street of the call."""
    for text in (match_address({"address_raw": "", "address": call.address}), call.place_address, call.cross_street):
        for part in INTERSECTION.split(street_part(text or "")):
            if part.strip():
                words, suffix = _ordered(part)
                if words:
                    yield words, suffix, _street(part)[1]


def _says_street(toks: list[str], words: list[str], suffix: str, pre) -> list[int]:
    """Where the street is said: its name, never with another kind of street or another direction."""
    out = []
    for i in _seq(toks, words):
        j = i + len(words)
        if j < len(toks) and toks[j] in SUFFIXES and suffix and toks[j] != suffix:
            continue
        if i and pre and toks[i - 1] in _DIRECTIONS and ABBR.get(toks[i - 1], toks[i - 1]) not in pre:
            continue
        out.append(i)
    return out


def calls_named(text: str, calls: Sequence[Call]) -> set[int]:
    """The calls whose place the words say: the surest kind that says any (their address; the place's whole name; the
    house number and the street; a street, a cross street or the place's own word)."""
    toks = _tokens(text)

    def address(c):
        return any(address_hit(text, a) for a in (c.address, c.place_address) if a)

    def name(c):
        return bool(c.place) and place_hit(text, c.place)

    def number(c):
        k = (c.address or "").split()
        if not k or not k[0][:1].isdigit():
            return False
        return any(i and same_number(toks[i - 1], k[0].lower())
                   for words, suffix, pre in _streets(c) for i in _says_street(toks, words, suffix, pre))

    def street(c):
        if any(_says_street(toks, *s) for s in _streets(c)):
            return True
        own = [w for w in WORD.findall((c.place or "").lower()) if w not in NOISE and w not in _GENERIC]
        own = [ABBR.get(w, w) for w in own]
        return len("".join(own)) >= 4 and any(              # ("... Avenue" after a park's name: the street)
            i + len(own) >= len(toks) or toks[i + len(own)] not in SUFFIXES or toks[i + len(own)] in own
            for i in _seq(toks, own))

    for test in (address, name, number, street):
        got = {c.id for c in calls if test(c)}
        if got:
            return got
    return set()


# -- the rule ----------------------------------------------------------------------------------------------------------


def judge(rig: Rig, calls: Sequence[Call], lines: Sequence[Line], phrases: Phrases, now: float) -> Verdict | None:
    """What the radio says of this Dispatched rig. calls: every open call automation works; lines: the fire channels'
    transmissions since rig.since (more may be given). None: nothing to do (or not yet)."""
    lines = sorted((x for x in lines if rig.since <= x.at <= now), key=lambda x: (x.at, x.id))
    found = exchanges(lines, rig.code, phrases)
    said = []                                           # understood: responding, on location, staging
    for x in lines:
        if x.control or x.rigs == (rig.code,):
            said += [(x, f) for f in _read(x, rig.code, phrases)[1] if f.intent in GOING]
    if found:                                           # (what it says on the call after that is that path's)
        said = [(x, f) for x, f in said if x.at < rig.put_at or x.at <= found[0][0].at]
    if said:
        if any(x.at >= rig.put_at for x, _ in said):
            return None                                 # said while on the call: statushints.py's own
        x, f = said[-1]
        if says_otherwise([y for y in lines if y.at > x.at and y.rigs == (rig.code,)], rig.code, phrases):
            return None                                 # it has said something else itself since
        picked = _call_for(rig, calls, x.text, x.at)
        if picked is None:
            return None
        sure, cands = picked
        return Verdict("words" if sure else "ask", cands, x.at, x.id, f.intent, f.said)
    if not found:
        return None
    x, with_it = found[0]
    if not_going(x, with_it, lines, rig.code, phrases):
        return None
    if any(y.pending and now - y.at < PENDING_S for y in (x, *with_it)):
        return None
    if x.at > rig.put_at + AUTO_S + ASK_S:
        return None
    picked = _call_for(rig, calls, " . ".join(y.text for y in (x, *with_it)), x.at)
    if picked is None:
        return None
    sure, cands = picked
    return Verdict("respond" if sure and x.at <= rig.put_at + AUTO_S else "ask", cands, x.at, x.id)


def _call_for(rig: Rig, calls: Sequence[Call], text: str, at: float) -> tuple[bool, tuple[int, ...]] | None:
    """(sure, the call or calls) for words said then; None: they are of a call the rig isn't on."""
    open_ = [c for c in calls if c.at <= at or c.id == rig.call]
    on = [c for c in open_ if c.id == rig.call or rig.code in c.listed or (rig.assumed and at - c.at <= ASSUMED_S)]
    heard = calls_named(text, open_) if len(open_) > 1 else set()
    if len(heard) == 1:
        [c] = heard
        if c == rig.call:
            return True, (c,)
        return (False, (c,)) if any(x.id == c for x in on) else None
    on = [c for c in on if c.id in heard] or on
    if len(on) > 1:
        on = [c for c in on if rig.code in c.listed] or on
    if not on:
        return None
    return len(on) == 1 and on[0].id == rig.call, tuple(sorted(c.id for c in on))


# -- on scene ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Riding:
    """A Responding rig of ours on a call."""
    code: str
    call: int
    since: float                      # the call's page, or its last release
    put_at: float                     # when it was on the call
    responding_at: float | None       # when it said, or was set, responding; None: not known


@dataclass(frozen=True)
class Reach:
    """Where the rig should be by now."""
    expected_s: float | None = None   # expected_s(): counted from responding_at (from the page: with turnout)
    source: str | None = None         # "fix" | "road" | "line" | None
    live_m: float | None = None       # a live fix's distance to the call, metres
    live_at: float | None = None      # ... and its time


@dataclass(frozen=True)
class Further:
    """An exchange of the rig's own after it went responding: every sign that may tell an arrival apart."""
    line: str
    at: float
    elapsed_s: float                  # since responding (not known: since the page)
    spoke_s: float                    # how long the rig talked
    by_rig: bool                      # the rig opened it (else 60 Control called it)
    first: bool                       # its first exchange since the page
    answer: str                       # 60 Control's words: "on_scene" | "question" | "other" | "" (none understood)
    otherwise: bool                   # its words, or the answer, say something else
    again: bool                       # they say responding: the first report again
    pending: float | None = None      # a transcript of it still to come: said at
    located: bool = False             # says_located(): taken without an answer, and however soon after responding


@dataclass(frozen=True)
class Onscene:
    at: float
    line: str
    confirmed: bool                   # 60 Control's words or a live fix say it too
    ask: bool = False                 # it says on location before it could be there: asked
    located: bool = False             # by the word "location" from its own radio


def expected_s(start, call, p, turnout: bool = False, road_s: float | None = None) -> float | None:
    """How long from responding to on scene: the drive from start (its station, or where it set out; [lon, lat]) to the
    call, by road (road_s) else the straight line; turnout: counted from the page. None: not known."""
    drive = road_s if road_s is not None else eta.drive_s(start, call, p) if start and call else None
    if drive is None:
        return None
    return drive + (p.turnout_min * 60.0 if turnout else 0.0)


def further_exchanges(ride: Riding, lines: Sequence[Line], phrases: Phrases, now: float) -> list[Further]:
    lines = sorted((x for x in lines if ride.since <= x.at <= now), key=lambda x: (x.at, x.id))
    base = ride.responding_at if ride.responding_at is not None else ride.since
    out = []
    pairs = exchanges(lines, ride.code, phrases)
    first = {x.id: i == 0 for i, (x, _) in enumerate(pairs)}
    have = {x.id for x, _ in pairs}
    alone = [(x, ()) for x in lines if x.id not in have and says_located(x, ride.code, phrases)]
    for x, with_it in sorted([*pairs, *alone], key=lambda p: (p[0].at, p[0].id)):
        located = says_located(x, ride.code, phrases)
        if x.at <= base + (0.0 if located else REPEAT_S):
            continue
        answers = [_read(y, ride.code, phrases)[2] for y in with_it if y.at >= x.at]
        answer = ""
        for text in (t for t in answers if t.strip()):
            answer = "question" if _ASKS.search(text) else "on_scene" if _THERE.search(text) else "other"
        waits = [y.at for y in (x, *with_it) if y.pending and now - y.at < PENDING_S]
        other = bool(says_otherwise((x, *with_it), ride.code, phrases, there=True)) \
            or back_in_service(x, with_it) \
            or any(y.control and _HELD.search(y.text) for y in with_it) \
            or any(y.control and _HELD.search(y.text) and (ride.code in _read(y, ride.code, phrases)[0]
                                                          or _ALL.search(y.text))
                   for y in lines if base < y.at < x.at)
        out.append(Further(x.id, x.at, x.at - base, max(0.0, x.end - x.at), all(y.at >= x.at for y in with_it),
                           first.get(x.id, not pairs), answer, other,
                           any(f.intent == "enroute" for f in _read(x, ride.code, phrases)[1]), min(waits, default=None),
                           located))
    return out


def judge_onscene(ride: Riding, lines: Sequence[Line], phrases: Phrases, now: float, reach: Reach = Reach(),
                  county_at: float | None = None, late_only: bool = False) -> Onscene | None:
    """What the radio says of this Responding rig. county_at: the county's "on location" time for the call. late_only
    (off): a rig whose only exchange came late, responding never known (responding_at None), on a call the county shows
    on location: that one exchange is taken as the arrival."""
    base = ride.responding_at if ride.responding_at is not None else ride.since
    if refuses([x for x in lines if base < x.at <= now], ride.code, phrases):
        return None
    early = None
    for f in further_exchanges(ride, lines, phrases, now):
        if f.pending is not None and not f.located:
            return None
        if f.otherwise or f.again:
            continue
        if f.answer == "on_scene":
            return Onscene(f.at, f.line, True, located=f.located)
        if reach.live_m is not None and reach.live_at is not None and abs(f.at - reach.live_at) <= FIX_NEAR_S:
            if reach.live_m <= AT_M:
                return Onscene(f.at, f.line, True, located=f.located)
            if reach.live_m > FAR_M:
                continue
        if f.located:                       # its own words: only the drive can speak against them
            if reach.expected_s is not None and f.elapsed_s < TOO_EARLY * reach.expected_s:
                early = early or Onscene(f.at, f.line, False, ask=True, located=True)
                continue
            return Onscene(f.at, f.line, False, located=True)
        if f.answer == "question" or not f.by_rig or f.elapsed_s > LATEST_S:
            continue
        only = late_only and ride.responding_at is None and f.first and county_at is not None and county_at <= f.at + 120.0
        if reach.expected_s is not None:
            if f.elapsed_s >= TOO_EARLY * reach.expected_s and (not f.first or ride.responding_at is not None or only):
                return Onscene(f.at, f.line, False)
        elif not f.first or only:     # no estimate: its only exchange may as well be the responding report
            return Onscene(f.at, f.line, False)
    return early


# -- on the CAD --------------------------------------------------------------------------------------------------------


class Talking:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock
        self._seen, self._due = None, 0.0               # nothing written and no transcript awaited: nothing to look at

    def on(self, switch: str = "talking_on") -> bool:
        if not getattr(self.cad, switch, True) or not self.auto._sure_60():
            return False
        self.cad.hints._refresh()
        return self.cad.hints.cfg.enabled

    # -- what is stored, as plain values ---------------------------------------------------------------------------

    def _calls(self) -> list[Call]:
        """The open calls automation works. A few reads however many there are (this runs on the sweep)."""
        L, ours = self.store.lists, self.auto._ours()
        rows = self.store.look("SELECT i.id, i.created_at, i.type, i.emergency, i.address, i.address_raw, i.place, "
                            "i.place_address, i.cross_street, a.paged_at, (SELECT MIN(x.dispatched_at) FROM assignments x "
                            "WHERE x.incident_id = i.id) AS first FROM incidents i JOIN auto_incidents a ON "
                            "a.incident_id = i.id WHERE i.status IN ('pending', 'active') AND a.tracked_at IS NOT NULL "
                            "ORDER BY i.id")
        listed: dict[int, set] = {}
        for s in self.store.look("SELECT incident_id, data FROM source_reports WHERE source != ? AND merged_into = '' AND "
                              "incident_id IN (SELECT value FROM json_each(?))",
                              (PAGING, json.dumps([r["id"] for r in rows]))):
            listed.setdefault(s["incident_id"], set()).update(
                ours[k]["name"] for n in json.loads(s["data"] or "{}").get("units") or [] if (k := unit_key(n)) in ours)
        out = []
        for r in rows:
            if not r["emergency"] and L.is_notification(r["type"]):    # (as automode._notif_held)
                continue
            began = r["paged_at"]
            if began is None:
                began = min(t for t in (r["first"], r["created_at"]) if t is not None)
            out.append(Call(r["id"], began, match_address(r), r["place"] or "", r["place_address"] or "",
                            r["cross_street"] or "", frozenset(listed.get(r["id"], ()))))
        return out

    def _channels(self, calls: list[Call]) -> tuple[set, set]:
        cfg = self.cad.hints.cfg
        tgs = set(cfg.talkgroups)
        for chans in self.cad.opchan.of([c.id for c in calls]).values():
            tgs |= {c["tg"] for c in chans}
        return tgs, set(cfg.channels)

    def _lines(self, calls: list[Call], rigs: list[tuple[Rig, dict]], live: Sequence[dict] = ()) -> list[Line]:
        """The fire channels' transmissions that can matter for those rigs: from the earliest page to the last window's
        end (not a whole day's radio for a call left open)."""
        since = min([r.since for r, _ in rigs] + [m["at"] - CALL_S for m in live])
        until = max([r.put_at + AUTO_S + ASK_S for r, _ in rigs] + [m["at"] + AUTO_S for m in live]
                    + [a["enroute_at"] + LATEST_S for _, a in rigs if a["enroute_at"] is not None]) + ANSWER_S
        tgs, names = self._channels(calls)
        out = []
        for r in self.store.look(
                'SELECT id, start, "end", channel, talkgroup, system, dispatcher, voice, rig, text, corr_text, status FROM '
                "radio_traffic WHERE start >= ? AND start <= ? AND (talkgroup IN (SELECT value FROM json_each(?)) OR "
                "(talkgroup IS NULL AND channel IN (SELECT value FROM json_each(?)))) ORDER BY start",
                (since, until, json.dumps(sorted(tgs)), json.dumps(sorted(names)))):
            tg = r["talkgroup"]
            if sourcekeys.is_context(r):
                continue
            control = bool(r["dispatcher"] or r["voice"])       # (voice: 60 Control under a rig's ID, #1484)
            rigs = () if control else tuple(x.strip() for x in (r["rig"] or "").split(",") if x.strip())
            text = stt_correct.shown_text(r) if (r["text"] or "").strip() else ""
            out.append(Line(r["id"], r["start"], r["end"] or r["start"], str(tg if tg is not None else r["channel"]),
                            rigs, control, text, not text and (r["status"] or "") in WAITING))
        return out

    def _rigs(self, calls: list[Call]) -> list[tuple[Rig, dict]]:
        """(Rig, row) of every rig of ours on those calls, whatever its status. row: the open assignment, with "name",
        "status" and "done" (the rule has had it)."""
        L, codes = self.store.lists, self.cad.hints.phrases.codes
        began = {c.id: c.at for c in calls}
        out = []
        for a in self.store.look(f"SELECT a.id, a.incident_id, a.unit_id, a.assigned_at, a.dispatched_at, a.enroute_at, "
                              f"a.onscene_at, u.name, u.status, {assumed('a')} AS assumed, (SELECT MAX(x.cleared_at) "
                              "FROM assignments x WHERE x.unit_id = a.unit_id) AS left_at, EXISTS (SELECT 1 FROM "
                              "auto_talking t WHERE t.assignment_id = a.id) AS done, EXISTS (SELECT 1 FROM auto_onscene o WHERE "
                              "o.assignment_id = a.id) AS arrived FROM assignments a JOIN units u ON "
                              "u.id = a.unit_id WHERE a.cleared_at IS NULL AND a.incident_id IN "
                              "(SELECT value FROM json_each(?)) ORDER BY a.id", (json.dumps(list(began)),)):
            if a["name"] not in codes or L.placeholder(a["name"]) or L.response(a["name"]) != "fire":
                continue
            iid = a["incident_id"]
            out.append((Rig(a["name"], iid, max(began[iid], a["left_at"] or 0.0),
                            max(a["assigned_at"] or 0.0, a["dispatched_at"] or 0.0), bool(a["assumed"])), a))
        return out

    def _dispatched(self, a: dict) -> bool:
        """Dispatched and nothing a person did with it since it was put on."""
        iid = a["incident_id"]
        if self.store.lists.role(a["status"]) != "dispatched" or a["status"] == self.auto._code("staging") \
                or a["enroute_at"] is not None or a["onscene_at"] is not None:
            return False
        marked = self.auto._marked_at(iid, f"unit:{a['name']}")
        if marked is not None and marked > (a["assigned_at"] or 0.0) + 1.0:
            return False                                # (the person who put it on set no status with that)
        return self.store.one("SELECT 1 AS x FROM auto_steps s JOIN auto_talking t ON t.step_id = s.id WHERE "
                              "s.incident_id = ? AND s.unit_id = ? AND s.undone_at IS NOT NULL", (iid, a["unit_id"])) is None

    # -- the look --------------------------------------------------------------------------------------------------

    def sweep(self, heard: bool = False) -> None:
        """Under AutoDispatch's lock. heard: a transcript just came, so look whatever was seen."""
        rev, now = self.store.rev, self.clock()
        if not heard and rev == self._seen and now < self._due:
            return
        self._seen, self._due = rev, float("inf")
        try:
            self._look_again(now)
        except BaseException:
            self._seen = None                           # (a write refused: done again at the next look)
            raise

    def _look_again(self, now: float) -> None:
        going, arriving = self.on(), self.on("talking_onscene_on")
        if not going and not arriving:
            return
        self.yield_()
        calls = self._calls()
        rigs = self._rigs(calls) if calls else []
        if not rigs:
            return
        row = self.auto._row()                          # (nothing said while PCFD dispatched)
        switched = row["updated_at"] if row else 0.0
        lines = [x for x in self._lines(calls, rigs, self._live("auto_onscene") + self._live()) if x.at >= switched]
        self._due = min((x.at + PENDING_S for x in lines if x.pending and x.at + PENDING_S > now), default=float("inf"))
        self._log([r for r, _ in rigs], lines)
        for rig, a in rigs:
            if a["done"] or not going:
                continue
            got = judge(rig, calls, lines, self.cad.hints.phrases, self.clock())
            if got is None or not self._dispatched(a):
                continue
            tied = self._tied(got.line)
            if tied and not tied & set(got.calls):
                continue                                # another call's, for a reason of its own
            u = self.store.unit(a["unit_id"])
            if u["status"] != a["status"]:
                self._due = 0.0                         # (changed since it was read: looked at again)
                continue
            if got.action == "ask":
                self._ask(got, u, a)
            else:
                self._set(got, u, a)
        if arriving:
            self._arrive(self._rigs(calls), lines)          # (read again: one may just have gone responding)

    # -- on scene --------------------------------------------------------------------------------------------------

    def _arrive(self, rigs: list, lines: list[Line]) -> None:
        """Responding rigs, and Dispatched ones whose own words put them on location."""
        L = self.store.lists
        for rig, a in rigs:
            role = L.role(a["status"])
            if role not in ("dispatched", "enroute") or a["status"] == self.auto._code("staging") \
                    or a["onscene_at"] is not None or a["arrived"]:
                continue
            ride = Riding(rig.code, rig.call, rig.since, rig.put_at, a["enroute_at"] if role == "enroute" else None)
            found = further_exchanges(ride, lines, self.cad.hints.phrases, self.clock())
            if not any(f.located or role == "enroute" for f in found):
                continue                                # (nothing to judge: no route or fix is looked at)
            got = judge_onscene(ride, lines, self.cad.hints.phrases, self.clock(), self._reach(ride, a))
            if got is None or (role == "dispatched" and not got.located):
                continue
            marked = self.auto._marked_at(rig.call, f"unit:{rig.code}")
            tied = self._tied(got.line)
            if (marked is not None and marked >= got.at and marked > rig.put_at + 1.0) or (tied and rig.call not in tied):
                continue
            u = self.store.unit(a["unit_id"])
            if not got.ask:
                self._set_onscene(got, u, a)
            elif self.store.one("SELECT 1 AS x FROM auto_steps WHERE kind = ? AND unit_id = ? AND ref = ?",
                                (KIND, u["id"], SCENE_REF + got.line)) is None:
                self.auto._step(rig.call, KIND, "radio", f"{u['name']} says on location: on scene?", got.at, unit=u,
                                ref=SCENE_REF + got.line, own_event=True, operator=OP)

    def _reach(self, ride: Riding, a: dict) -> Reach:
        """Where the maps have it, read and not changed: the route's drive time, else from its station; a live fix."""
        inc = self.store.incident(ride.call)
        to = [inc["lon"], inc["lat"]] if inc.get("lat") is not None and inc.get("lon") is not None else None
        base = ride.responding_at if ride.responding_at is not None else ride.since
        p, routes = self.cad.eta, self.cad.routes
        road, source = None, None
        got = routes.drive_of(ride.code, ride.call) if routes is not None else None
        if got is not None:
            secs, by, t0 = got
            road, source = (secs if t0 is None else max(0.0, t0 + secs - base)), by
        start = None
        if road is None and to:
            station = self.store.unit(a["unit_id"])["station"]
            start = next((f["ll"] for f in self.cad.firehouses if station and f["name"] == station), None)
            if start and routes is not None:
                r = routes.to_one({ride.code: start}, to, inc, quarters={ride.code: station}).get(ride.code)
                road = r[0] if r else None
            source = ("road" if road is not None else "line") if start else None
        secs = expected_s(start, to, p, turnout=ride.responding_at is None, road_s=road)
        pos = mapview.fresh_position((self.cad.positions() or {}).get(ride.code), self.clock()) if to else None
        choice = self.cad.rigs.choice
        if pos is None or choice is not None and choice.crew_only(ride.code, pos):
            return Reach(secs, source)
        return Reach(secs, "fix", eta.haversine_km([pos["lon"], pos["lat"]], to) * 1000.0, pos["at"])

    def _set_onscene(self, got: Onscene, u: dict, a: dict) -> None:
        L, iid = self.store.lists, a["incident_id"]
        code = self.auto._code("onscene")
        if not code:
            return
        said = "talked with 60 Control again"
        was = self.store.unit(u["id"])
        def also(db):
            db.execute("UPDATE assignments SET onscene_at = ? WHERE id = ?", (got.at, a["id"]))
            self.store.dispatch_not_after_status(db, a["id"])
            sid = self.auto._step_in(db, iid, "status", "radio", f"{u['name']} "
                                     f"{L.status_phrase(code, u['name'], u['board'])}: {said}", got.at, unit=u,
                                     prev=was["status"], status=code, col="onscene_at", ref=got.line,
                                     event_kind="status")
            db.execute("INSERT OR REPLACE INTO auto_onscene (assignment_id, incident_id, unit_id, step_id, traffic_id, "
                       "prev, prev_at, marked) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (a["id"], iid, u["id"], sid, got.line,
                       was["status"], was["status_at"], int(not got.confirmed)))
        try:
            self.store.set_unit_status(u["id"], code, OP, why=f"Status from radio (heard {_hms(got.at)}, {said})",
                                       by="radio", cause=oos_cause("radio", f"radio {said}", "onscene", got.line, iid),
                                       then=also)
        except OosLocked:
            return
        self.cad.radiolog.units_soon(iid)

    def _tied(self, tid: str) -> set[int]:
        """The open calls the radio log has it on for a reason of its own."""
        return {r["incident_id"] for r in self.store.q(
            "SELECT l.incident_id FROM radio_links l JOIN incidents i ON i.id = l.incident_id WHERE l.traffic_id = ? AND "
            "l.why IN ('manual', 'mention', 'fireground', 'airport') AND i.status IN ('pending', 'active')", (tid,))}

    def _log(self, rigs: list[Rig], lines: list[Line]) -> None:
        """Each rig's exchanges since the page, on its call's radio log: never one already on another call, or one a
        person took off this one."""
        want = []
        for rig in rigs:
            since = [x for x in lines if x.at >= rig.since]
            for x, with_it in exchanges(since, rig.code, self.cad.hints.phrases):
                want += [(x.id, rig.call, "unit", rig.code), *((y.id, rig.call, "dispatcher", rig.code) for y in with_it)]
        if not want:
            return
        ids = json.dumps([w[0] for w in want])
        linked = {r["traffic_id"] for r in self.store.q(
            "SELECT traffic_id FROM radio_links WHERE traffic_id IN (SELECT value FROM json_each(?))", (ids,))}
        off = {(r["traffic_id"], r["incident_id"]) for r in self.store.q(
            "SELECT traffic_id, incident_id FROM radio_link_exclusions WHERE traffic_id IN (SELECT value FROM "
            "json_each(?))", (ids,))}
        for tid, iid, why, unit in want:
            if tid in linked or (tid, iid) in off:
                continue
            linked.add(tid)
            with self.store.tx() as db:
                self.cad.comms._auto(db, tid, iid, why, unit)
            self.cad.comms.rev += 1

    def _set(self, got: Verdict, u: dict, a: dict) -> None:
        L, iid = self.store.lists, got.calls[0]
        code = self.auto._code(got.intent)
        if not code:
            return
        heard = f"heard {_hms(got.at)}"
        said = f"“{got.said}”" if got.action == "words" else "talked with 60 Control"
        was = self.store.unit(u["id"])
        col = {"enroute": "enroute_at", "onscene": "onscene_at"}.get(L.role(code), "")

        def also(db):
            if col:
                db.execute(f"UPDATE assignments SET {col} = ? WHERE id = ?", (got.at, a["id"]))
                self.store.dispatch_not_after_status(db, a["id"])
            sid = self.auto._step_in(db, iid, "status", "radio", f"{u['name']} "
                                     f"{L.status_phrase(code, u['name'], u['board'])}: {said}", got.at, unit=u,
                                     prev=was["status"], status=code, col=col, ref=got.line, event_kind="status")
            db.execute("INSERT INTO auto_talking (assignment_id, incident_id, unit_id, step_id, traffic_id, prev, "
                       "prev_at, marked) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (a["id"], iid, u["id"], sid, got.line,
                       was["status"], was["status_at"], int(got.action == "respond")))
        try:
            self.store.set_unit_status(u["id"], code, OP, why=f"Status from radio ({heard}, {said})", by="radio",
                                       cause=oos_cause("radio", f"radio {said}", got.intent, got.line, iid), then=also)
        except OosLocked:
            return
        self.cad.radiolog.units_soon(iid)

    def _ask(self, got: Verdict, u: dict, a: dict) -> None:
        with self.store.tx() as db:
            for iid in got.calls:
                self.auto._step_in(db, iid, KIND, "radio", f"{u['name']} talked with 60 Control: responding?", got.at,
                                   unit=u, ref=REF + got.line, own_event=True, operator=OP)
            db.execute("INSERT INTO auto_talking (assignment_id, incident_id, unit_id, traffic_id) VALUES (?, ?, ?, ?)",
                       (a["id"], a["incident_id"], u["id"], got.line))

    # -- afterwards ------------------------------------------------------------------------------------------------

    def _live(self, table: str = "auto_talking") -> list[dict]:
        """The statuses still shown unconfirmed."""
        return self.store.q(f"SELECT t.*, s.status, s.made_at, s.unit, s.at FROM {table} t JOIN auto_steps s ON s.id = "
                            "t.step_id JOIN units u ON u.id = t.unit_id JOIN assignments a ON a.id = t.assignment_id "
                            "WHERE t.marked = 1 AND s.undone_at IS NULL AND u.status = s.status AND a.cleared_at IS NULL")

    def confirm(self, iid: int, uid: int) -> None:
        """Something else says it too: the mark goes."""
        with self.store.tx() as db:
            db.execute("UPDATE auto_talking SET marked = 0 WHERE incident_id = ? AND unit_id = ? AND marked = 1",
                       (iid, uid))

    def confirm_onscene(self, iid: int, uid: int) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE auto_onscene SET marked = 0 WHERE incident_id = ? AND unit_id = ? AND marked = 1",
                       (iid, uid))

    def _yield_onscene(self) -> None:
        live = self._live("auto_onscene")
        if not live or not self.on("talking_onscene_on"):
            return
        calls = self._calls()
        rigs = {a["id"]: (rig, a) for rig, a in self._rigs(calls)}
        lines = self._lines(calls, list(rigs.values()), live) if rigs else []
        P = self.cad.hints.phrases
        for m in live:
            if m["assignment_id"] not in rigs or all(x.id != m["traffic_id"] for x in lines):
                continue                                # (a line that isn't read says nothing)
            rig, a = rigs[m["assignment_id"]]
            mine = [x for x in lines if x.at >= min(rig.since, m["at"] - CALL_S)]
            marked = self.auto._marked_at(m["incident_id"], f"unit:{m['unit']}")
            pair = [(x, w) for x, w in exchanges(mine, rig.code, P) if x.id == m["traffic_id"]] \
                or [(x, ()) for x in mine if x.id == m["traffic_id"] and says_located(x, rig.code, P)]
            if marked is not None and marked > m["made_at"]:
                self.confirm_onscene(m["incident_id"], m["unit_id"])
            elif not pair or says_otherwise((pair[0][0], *pair[0][1]), rig.code, P, there=True) \
                    or any(y.control and _HELD.search(y.text) for y in pair[0][1]) or back_in_service(*pair[0]) \
                    or refuses([x for x in mine if x.at > m["at"]], rig.code, P):
                self._take_back(m, "auto_onscene", "onscene_at", "responding")
            elif self.auto.county_or_words({m["incident_id"]}, rig.code, m["unit_id"], "onscene") \
                    or any(_THERE.search(y.text) for y in (pair[0][0], *pair[0][1])):
                self.confirm_onscene(m["incident_id"], m["unit_id"])
            elif (r := self._reach(Riding(rig.code, rig.call, rig.since, rig.put_at, a["enroute_at"]), a)).live_m \
                    is not None and r.live_m <= AT_M:
                self.confirm_onscene(m["incident_id"], m["unit_id"])

    def yield_(self) -> None:
        """Before words are read, and on each sweep: a live mark confirmed, or taken back when the radio no longer
        reads that way (words that say something else, another rig's radio after all)."""
        self._yield_onscene()
        live = self._live()
        if not live or not self.on():
            return
        calls = self._calls()
        rigs = {a["id"]: (rig, a) for rig, a in self._rigs(calls)}
        if not rigs:
            return
        lines = self._lines(calls, list(rigs.values()), live)
        P = self.cad.hints.phrases
        for m in live:
            if m["assignment_id"] not in rigs or all(x.id != m["traffic_id"] for x in lines):
                continue
            rig = rigs[m["assignment_id"]][0]
            mine = [x for x in lines if x.at >= min(rig.since, m["at"] - CALL_S)]
            marked = self.auto._marked_at(m["incident_id"], f"unit:{m['unit']}")
            if marked is not None and marked > m["made_at"]:
                self.confirm(m["incident_id"], m["unit_id"])
            elif self._no_longer(m["traffic_id"], mine, rig.code):
                self._take_back(m)
            elif self.auto.county_or_words_responding({m["incident_id"]}, rig.code, m["unit_id"]) \
                    or any(f.intent == "enroute" for x in mine if x.control or x.rigs == (rig.code,)
                           for f in _read(x, rig.code, P)[1]):
                self.confirm(m["incident_id"], m["unit_id"])

    def _no_longer(self, tid: str, lines: list[Line], code: str) -> bool:
        """The radio doesn't read that way any more: that exchange is gone (another rig's radio after all), or
        not_going()."""
        P = self.cad.hints.phrases
        pair = next(((x, w) for x, w in exchanges(lines, code, P) if x.id == tid), None)
        return pair is None or not_going(*pair, lines, code, P)

    def _take_back(self, m: dict, table: str = "auto_talking", col: str = "enroute_at", back: str = "dispatched") -> None:
        """The rig as it was before, the time it was Dispatched since too, so that the words are judged as if this had
        never been."""
        iid, now = m["incident_id"], self.clock()
        u = self.store.unit(m["unit_id"])
        with self.store.tx() as db:
            db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (m["prev"], m["prev_at"], u["id"]))
            db.execute(f"UPDATE assignments SET {col} = NULL WHERE id = ?", (m["assignment_id"],))
            self.store._history(db, u["id"], u["status"], m["prev"], iid, OP, now, "the radio says otherwise")
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (now, OP, m["step_id"]))
            self.store._event(db, iid, "status", f"{u['name']} back to {back}: the radio says otherwise", OP,
                              u["id"], now)
            db.execute(f"DELETE FROM {table} WHERE assignment_id = ?", (m["assignment_id"],))
        if col == "enroute_at":
            self.store.restore_placeholders(iid, u["id"], OP)

    # -- shown and answered ----------------------------------------------------------------------------------------

    def _open_asks(self) -> list[dict]:
        """The questions still standing: the rig is still on the assignment it was asked about, never off a call since."""
        return self.store.q(
            "SELECT s.id, s.incident_id, s.unit, s.unit_id, s.text, s.ref FROM auto_steps s JOIN assignments a "
            "ON a.unit_id = s.unit_id AND a.cleared_at IS NULL WHERE s.kind = ? AND s.undone_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM assignments x WHERE x.unit_id = s.unit_id AND x.cleared_at >= s.made_at) "
            "AND CASE WHEN substr(s.ref, 1, ?) = ? THEN a.incident_id = s.incident_id AND a.assigned_at <= s.made_at "
            "ELSE EXISTS (SELECT 1 FROM auto_talking t WHERE t.assignment_id = a.id AND t.step_id IS NULL AND "
            "? || t.traffic_id = s.ref) END", (KIND, len(SCENE_REF), SCENE_REF, REF))

    def reaffirmed(self, iid: int | None, names: list[str], operator: str = "") -> None:
        """A person put these rigs on this call again, or the county newly lists them on it: a rig on it is no longer
        asked whether it is responding to another."""
        ids = [r["id"] for r in self.store.q(
            "SELECT s.id FROM auto_steps s JOIN assignments a ON a.unit_id = s.unit_id AND a.cleared_at IS NULL "
            "JOIN units u ON u.id = s.unit_id WHERE s.kind = ? AND s.undone_at IS NULL AND substr(s.ref, 1, ?) != ? "
            "AND a.incident_id = ? AND s.incident_id != ? AND u.name IN (SELECT value FROM json_each(?))",
            (KIND, len(SCENE_REF), SCENE_REF, iid, iid, json.dumps(names)))]
        if not ids:
            return
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id IN (SELECT value FROM json_each(?))",
                       (self.clock(), operator, json.dumps(ids)))

    def decorate(self, incs: list[dict]) -> None:
        """inc["auto"]["responding_asks"] = [{id, unit, text}]; an assignment shown unconfirmed: "unconfirmed"."""
        marked = {m["assignment_id"] for t in ("auto_talking", "auto_onscene") for m in self._live(t)}
        asks = self._open_asks()
        role = self.store.lists.role
        for x in asks:
            x["scene"] = x["ref"].startswith(SCENE_REF)
        asks = [x for x in asks if role(self.store.unit(x["unit_id"])["status"]) in
                (("dispatched", "enroute") if x["scene"] else ("dispatched",))]
        for inc in incs:
            for a in inc.get("assignments") or []:
                if a.get("id") in marked:
                    a["unconfirmed"] = True
            if inc.get("auto") is not None:
                inc["auto"]["responding_asks"] = [
                    {"id": x["id"], "unit": x["unit"], "text": x["text"], "scene": x["scene"]} for x in asks
                    if x["incident_id"] == inc["id"] and inc["status"] in ("pending", "active")]

    def answer(self, iid: int, sid: int, responding: bool, operator: str = "") -> dict:
        """Under AutoDispatch's lock. Yes: responding on this call, a person's; the other calls' questions go too."""
        if not isinstance(responding, bool):
            raise CadError("responding: true or false")
        s = self.store.one("SELECT * FROM auto_steps WHERE id = ? AND incident_id = ? AND kind = ?", (sid, iid, KIND))
        if s is None:
            raise CadError("nothing asked on this event")
        if s["undone_at"] is not None:
            raise CadError("already answered")
        scene = s["ref"].startswith(SCENE_REF)
        what = "on scene" if scene else "responding"
        if responding:
            L = self.store.lists
            u = self.store.unit(s["unit_id"])
            if self.store.incident(iid)["status"] not in ("pending", "active"):
                raise CadError("the call is closed")
            if all(x["id"] != sid for x in self._open_asks()):
                raise CadError(f"{u['name']} has moved on since it was asked")
            if L.role(u["status"]) not in (("dispatched", "enroute") if scene else ("dispatched",)):
                raise CadError(f"{u['name']} is {L.status_phrase(u['status'], u['name'], u['board'])} now")
            self.auto.mark_units(iid, [u["name"]], operator)
            self.store.set_unit_status_on(u["id"], self.auto._code("onscene" if scene else "enroute"), iid, operator, by=PERSON,
                                          why=f"Status from radio (heard {_hms(s['at'])})")
        now = self.clock()
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (now, operator, sid))
            if responding:
                db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE kind = ? AND unit_id = ? AND "
                           "ref = ? AND undone_at IS NULL", (now, operator, KIND, s["unit_id"], s["ref"]))
            else:
                self.store._event(db, iid, "auto", f"{s['unit']} {what}? dismissed", operator, at=now)
        return {"ok": True, "step": sid, "incident_id": iid, "unit": s["unit"], "what": what}
