"""60 Control's second page for a call that grows: "Port Chester, upgrade of your last alarm, a full department
response, <address>, <type>" (#1650). Two pure decisions, replayable over old pages:

    read_upgrade(text)   what one page's words are: an upgrade, news on the last alarm, a cancel of it, or none of those
    which_call(...)      the call it is about: the one it joins by itself, else the one its own card asks about

A real other call hidden is far worse than a duplicate: a page joins by itself only with the phrase, and then only the
one open call at the address it says or, when it says none, the newest open call of ours that was paged. An address
elsewhere never joins; two calls it could be, or a call closed minutes ago, are a card of its own with the question."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection, Sequence

UPGRADE, NEWS, CANCEL = "upgrade", "news", "cancel"
UPGRADE_S = 6 * 3600.0          # a call older than this is never joined (sources.CALL_OPEN_S)
CLOSED_ASK_S = 30 * 60.0        # a call closed this short a while ago: never reopened, the card asks

_F = r"(?:(?:of|on|to|for|your|you|the|a|an|this|that|our|last|left|prior|previous|first|initial|original) )"
_LAST = r"(?:last|left|prior|previous)"
_VERB = r"up ?grad(?:e|ed|es|ing)"
_FULL = re.compile(r"\bfull (?:department|dept|response|assignment)\b|\bgeneral alarm\b|\ball hands\b")
_FULL_ASKED = re.compile(r"\bfull (?:response|assignment)\b|\bfull (?:department|dept) respon")
_ALERT = re.compile(r"\balert (?:level )?(?:\d|one|two|three)\b")
_NEGATED = re.compile(rf"\b(?:no|not|don t|do not|negative) (?:{_F}){{0,2}}{_VERB}\b")
_CANCELLED = re.compile(r"\b(?:cancel\w*|disregard\w*)\b")
_REFERS = re.compile(rf"\b(?:{_LAST}|your|upgrad\w*|update\w*) (?:\w+ )?(?:alarm|assignment|dispatch)\b")
_UPGRADES = tuple(re.compile(p) for p in (
    rf"\b{_VERB} (?:\w+ ){{0,3}}?(?:alarm|assignment)\b",           # "upgrade of your alarm", "upgraded Vlasso Alarm"
    rf"\b{_VERB} {_F}{{0,4}}{_LAST} (?:dispatch|call)\b",
    rf"\bupdated? (?!on\b){_F}{{0,3}}{_LAST} (?:alarm|assignment)\b",   # "update last assignment"
    rf"\bup here (?:\w+ ){{0,2}}{_LAST} (?:alarm|assignment)\b",        # "upgrade" heard "mark up here"
))
_NEWS = re.compile(rf"\bupdated? (?:on|to|of|for) {_F}{{0,3}}{_LAST} (?:alarm|assignment|dispatch|call)\b")
_MENTIONS = re.compile(rf"\b(?:{_VERB}|re ?dispatch\w*)\b")
_OF_LAST = re.compile(rf"\b(?:your|the) {_LAST} (?:alarm|assignment)\b")


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def read_upgrade(text: str) -> str:
    """"upgrade" (the call grew), "news" (an update on the last alarm, no new response), "cancel" (of the last alarm:
    never an upgrade), else "". text: one page's words."""
    t = _plain(text)
    if not t:
        return ""
    if _CANCELLED.search(t) and _REFERS.search(t):
        return CANCEL
    if _ALERT.search(t) or _NEGATED.search(t):               # an airport alert level: sizeup/airport_watch.py's
        return ""
    if any(p.search(t) for p in _UPGRADES):
        return UPGRADE
    if _FULL.search(t) and _MENTIONS.search(t):
        return UPGRADE
    if _FULL_ASKED.search(t) and (_OF_LAST.search(t) or _NEWS.search(t)):
        return UPGRADE
    return NEWS if _NEWS.search(t) else ""


@dataclass(frozen=True)
class Call:
    """A call a page may be about."""
    id: int
    addresses: tuple[str, ...]            # every way its place is written
    created_at: float
    paged: bool                           # a page of ours is on it
    departments: tuple[str, ...] = ()     # who was paged (scope.dept_key); (): not known
    closed_at: float | None = None        # None: open


@dataclass(frozen=True)
class Choice:
    join: int | None = None               # the call the page joins by itself
    ask: int | None = None                # else: the call its own card asks about ("Upgrade of #N?")
    why: str = ""


def usable(address: str) -> bool:
    """An address that can be compared: a house number or a street with its suffix, an intersection, a mile marker."""
    from sizeup.cad.sources import place_key
    from sizeup.dispatch import highway
    if highway(address) is not None:
        return True
    k = place_key(address)
    return k is not None and (k[0] == "x" or (k[0] == "addr" and bool(k[1] or k[3])))


def fit(said: str, address: str) -> str:
    """A page's address against one of a call's: "same" (the number, doubled too, and a like street; the
    intersection; the marker), "street" (a like street and a house number missing on a side), "near" (one of number
    and street fits), "other"."""
    from sizeup.cad import pagematch
    from sizeup.cad.sources import Sources, halved, place_key, same_place, same_place_halved
    if same_place(said, address) or same_place_halved(said, address, True, False):
        return "same"
    a, b = place_key(said), place_key(address)
    if a is None or b is None or a[0] != "addr" or b[0] != "addr":
        if a is not None and b is not None and {a[0], b[0]} == {"addr", "x"}:
            one, crossing = (a, b) if a[0] == "addr" else (b, a)
            return "near" if any(Sources._like_street(one[4], st[2]) for st in crossing[1]) else "other"
        return "other"
    street = Sources._like_street(a[4], b[4])
    if not a[1] or not b[1]:
        return "street" if street else "other"
    half = (place_key(halved(said) or "") or ("", ""))[1]
    number = pagematch.number_fit(a[1], b[1], half)
    if street:
        return "same" if number in ("exact", "doubled", "range") else "near" if number in ("misread", "near") else "other"
    return "near" if number in ("exact", "doubled") else "other"


def which_call(said: Sequence[str], at: float, calls: Sequence[Call], departments: Collection[str] = (),
               other_town: bool = False) -> Choice:
    """The call an upgrade (or news) page is about. said: every address its words have; at: when it aired;
    departments: whose tones it has (scope.dept_key); other_town: its words name another town's call."""
    calls = sorted((c for c in calls if at - c.created_at <= UPGRADE_S), key=lambda c: (-c.created_at, -c.id))
    live = [c for c in calls if c.closed_at is None]
    ended = [c for c in calls if c.closed_at is not None and at - c.closed_at <= CLOSED_ASK_S]
    ours = [c for c in live if c.paged and (not departments or not c.departments or set(departments) & set(c.departments))]
    said = [x for x in dict.fromkeys(said) if usable(x)]
    if not said:
        if other_town:
            return Choice(why="another town, no address")
        if ours:
            return Choice(join=ours[0].id, why="no address: the newest paged call")
        was = next((c for c in ended if c.paged), None)
        return Choice(ask=was.id, why="closed") if was else Choice(why="no paged call")
    fits = {c.id: {fit(x, y) for x in said for y in c.addresses if y} for c in calls}
    same = [c for c in live if "same" in fits[c.id]]
    if len(same) == 1:
        return Choice(join=same[0].id, why="the address")
    if same:
        return Choice(ask=same[0].id, why="two calls there")
    was = next((c for c in ended if "same" in fits[c.id]), None)
    if was:
        return Choice(ask=was.id, why="closed")
    street = [c for c in live if "street" in fits[c.id]]
    if len(street) == 1 and not other_town and not any("near" in fits[c.id] for c in live):
        return Choice(join=street[0].id, why="the street")
    close = next((c for c in live if fits[c.id] & {"street", "near"}), None)
    if close:
        return Choice(ask=close.id, why="the address is not quite it")
    if ours and not other_town:
        return Choice(ask=ours[0].id, why="another address")
    return Choice(why="another address")
