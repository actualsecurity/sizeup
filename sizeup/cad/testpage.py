"""Is a page only a test (#1682)? Pure over plain values, so it can be replayed over every stored page.

A page is a test only when its words say so AND it names nothing to go to AND nothing else is said beside the test, the
department, the time and a count. The worst outcome is a real page taken for a test (no card, no sound): in doubt it is
a real page. Speech-to-text loses the lead-in ("Port Chester" heard as other words), so a few unknown words are passed
over, only when the test is said twice or as "test only"."""
from __future__ import annotations

import re

from sizeup import dispatch

MAX_LEFTOVER = 3

_SAYS_ONLY = re.compile(r"\b(?:test only|only test)\b")
_ON_A_TEST = re.compile(r"\bon (?:a|the) test\b")
# who is called, taken out before the words left are read ("four shots": Port Chester as heard on the air)
_WHO = re.compile(r"\b(?:(?:port|por|fort|for) ?chester|porchester|(?:ports?ch|porch) ?ester|four shots|rye ?brook)"
                  r"(?: (?:fire|department|dept|fd|village))*\b|\bfire department\b")
_ITS_TIME = re.compile(r"\bits (?=\d)")     # "it's 1041" (_words drops the apostrophe)
_NUMBER = frozenset("zero oh o one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                    "sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred "
                    "sixth 6th".split())
# what a test page is made of
_PLAIN = frozenset("test only on a an the this is it to and of for control ctrl time out hours hrs".split())
_TROUBLE = frozenset((
    "fire smoke flames alarm alarms help mayday emergency unconscious unresponsive breathing choking fell fallen injured "
    "injury hurt trapped bleeding pain chest arrest cpr accident crash mva collision overturned gas odor leak leaking "
    "monoxide flood flooding wires explosion shot shooting stabbing stabbed assault seizure stroke overdose sick patient "
    "victim ambulance disregard").split())
# never passed over: trouble, a change of mind, where something is, and what this rule is not about (aircraft, drills)
_NEVER = _TROUBLE | frozenset((
    "urgent breathe not no never down fall stuck heart carbon co water wire fired person male female child baby ems "
    "medical medic respond responding needed need request requesting assist aid send now active real actual cancel "
    "canceled cancelled upgrade at in near behind beside by between cross across front rear "
    "corner over under off exit mile bridge route highway parkway "
    "drill exercise aircraft airplane plane jet helicopter airport runway alert").split())


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower().replace("'", ""))


def _number(w: str) -> bool:
    return w.isdigit() or w in _NUMBER


def _forbidden() -> set[str]:
    out = set(_NEVER) | dispatch._type_words() | dispatch.PLACE_WORDS | dispatch.NOT_A_PLACE | dispatch.STREET_WORDS
    out |= {w for u in dispatch.UNIT_WORDS for w in u.split()} | {"engines", "car", "chief", "squad", "truck"}
    out |= {w for k in dispatch.SUFFIX[3:-1].split("|") for w in k.split()}
    out |= {w for t in dispatch._other_towns() for w in t.split()}
    return out - _PLAIN


def _names_nothing(where: str) -> bool:
    """A heard location that is only the test's own words and numbers ("a test", "port test 671", read as a place): no
    street. ("port": half of the department's name.)"""
    return all(w in _PLAIN or w == "port" or _number(w) for w in _words(_WHO.sub(" ", " ".join(_words(where)))))


def names_something(*, type_: str = "", address: str = "", place: str = "", cross: str = "", units=()) -> bool:
    """A call type, somewhere to go or a rig."""
    return (str(type_ or "") not in ("", "Unknown") or bool(str(place or "").strip() or str(cross or "").strip())
            or bool(list(units or ())) or not _names_nothing(address))


def better(text: str, *, type_: str = "", address: str = "", cross: str = "", units=()) -> bool:
    """Words read later, on a page already taken for a test: a card then? A call type, a rig, a street or a named place,
    or a word of trouble. Another garble of the test is not."""
    where = set(_words(address))
    streets = dispatch.STREET_WORDS | dispatch.PLACE_WORDS | {w for k in dispatch.SUFFIX[3:-1].split("|") for w in k.split()}
    return (names_something(type_=type_, cross=cross, units=units) or bool(where & streets) or bool(dispatch.addresses(text))
            or bool(set(_words(text)) & _TROUBLE))


def is_test(text: str, *, type_: str = "", address: str = "", place: str = "", cross: str = "", units=()) -> bool:
    """text: the page's words. type_: the call type heard ("" or "Unknown": none). address: the location as heard.
    place: what the map made of it. cross: cross streets. units: rigs named or asked for."""
    said = " ".join(_words(text))
    only = bool(_SAYS_ONLY.search(said)) or said.split().count("test") >= 2
    if not only and not _ON_A_TEST.search(said):
        return False
    if names_something(type_=type_, address=address, place=place, cross=cross, units=units):
        return False
    rest = _WHO.sub(" | ", _ITS_TIME.sub("", said)).split()
    bad = _forbidden()
    left = 0
    for before, w in zip([""] + rest, rest):
        if w == "|" or w in _PLAIN or _number(w):
            continue
        # a word right after a number may be a street's name ("12 Sample")
        if w in bad or _number(before):
            return False
        left += 1
    return left <= (MAX_LEFTOVER if only else 0)
