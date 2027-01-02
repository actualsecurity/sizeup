"""Does an intel event concern us (#1765): the one place that answers it, with its reason.

    judge(...) -> (what, why)        kept on the event (Event.concerns / concerns_why); label() / reason() say it

    ours       in our district
    affects    not in it, but it would affect us: within near_m of our district (Settings: concern_near_m, 400), or
               mutual aid to or from us (a rule with "asks_us": true), or our companies called for (the pack's
               "asks_us" phrases: data/intel/fire.json, ems.json)
    elsewhere  another town's
    unknown    no place and no town known, or what is known disagrees: never taken for ours
    ""         not judged (the airport pack's events; one from before this)

Our district is its shape (district_m: metres to it, 0 inside), so a point decides over a town's name: a town's name is
read only where there is no point. In this order:

    1  a confirmed point: in the district, near it, or elsewhere
    2  a town the words say the call is in (engine.towns_said; ours also by sent_to): ours or not. Another town said and an unconfirmed
       point near us: the point; in our district: unknown ("conflict")
    3  an unconfirmed point, as 1
    4  the heard place's town (a street without a point), else the town a call was handed to, else who said it
       (model.resolved_town)
    5  the source's own town, when it has one only

An event that none of these puts in or near our district, but that asks for mutual aid from us, affects us.

Nothing is pushed, held or shown differently for it here: it is recorded and shown. Pure: no I/O, no clock."""

from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from functools import lru_cache

OURS, AFFECTS, ELSEWHERE, UNKNOWN = "ours", "affects", "elsewhere", "unknown"
LABELS = {OURS: "ours", AFFECTS: "affects us", ELSEWHERE: "elsewhere", UNKNOWN: "not known"}
# why, as stored: a key, and for some ":" and a value (metres, a town)
REASONS = {"inside": "In our district", "near": "{} m from our district", "far": "Outside our district", "asks": "Our companies or mutual aid asked for",
           "said": "Said: {}", "town": "Town: {}", "source": "The channel's town: {}", "conflict": "The place and the town said disagree",
           "nowhere": "No place or town known"}


ONE_WORD = 0.9                      # this alike to a town's name without its space: it ("westchester" is 0.73 of Port Chester)


def point(m: float, near_m: float) -> tuple[str, str]:
    """A point this many metres from our district (0 inside)."""
    if m <= 0:
        return OURS, "inside"
    return (AFFECTS, f"near:{max(1, round(m))}") if m <= near_m else (ELSEWHERE, "far")


def judge(*, distance_m: float | None = None, confirmed: bool = False, said=(), town: str = "", source_towns=(),
          ours=(), near_m: float = 400.0, asks: bool = False) -> tuple[str, str]:
    """(what, why): the module's doc. distance_m: the heard place's point to our district (None: no point, or our district
    not known now); said: the towns the words say it is in; town: resolved_town(); source_towns: the channel's own; ours:
    our towns' names."""
    mine = {str(t).lower() for t in ours if t}

    def named(towns, key: str) -> tuple[str, str] | None:
        ts = sorted({str(t) for t in towns if t}, key=str.lower)
        if not ts:
            return None
        us = [t for t in ts if t.lower() in mine]
        if us and len(us) < len(ts):
            return UNKNOWN, "conflict"        # ours and another one: which, not known
        return (OURS if us else ELSEWHERE), f"{key}:{(us or ts)[0].title()}"

    at = point(distance_m, near_m) if distance_m is not None and math.isfinite(distance_m) else None
    got = at if confirmed else None
    if got is None:
        got = named(said, "said")
        if got is not None and at is not None and got[0] != OURS and at[0] != ELSEWHERE:
            # beside our border both can be true: another town's name and a point near us
            got = at if at[0] == AFFECTS or got[0] == UNKNOWN else (UNKNOWN, "conflict")
    if got is None:
        own = [t for t in source_towns if t]
        got = at or named([town], "town") or (named(own, "source") if len(own) == 1 else None) or (UNKNOWN, "nowhere")
    return (AFFECTS, "asks") if asks and got[0] in (ELSEWHERE, UNKNOWN) else got


@lru_cache(maxsize=4096)
def _ours_as_one(word: str, ours: tuple) -> str:
    return next((t for t in ours if " " in t and SequenceMatcher(None, word.lower(), t.lower().replace(" ", "")).ratio() >= ONE_WORD), "")


def respell(text: str, ours) -> str:
    """Our towns' names as speech-to-text runs them together ("Portchester", a letter off: "Rybrook") or on ("Port
    Chesterton") as they are."""
    mine = tuple(str(t) for t in ours if t)
    if not mine:
        return str(text or "")
    out = re.sub(r"[A-Za-z]{6,}", lambda m: _ours_as_one(m.group(0), mine) or m.group(0), str(text or ""))
    return re.sub(rf"\b({'|'.join(map(re.escape, mine))})[a-z]{{1,3}}\b", r"\1", out, flags=re.I)


def sent_to(texts, ours) -> set[str]:
    """Our towns (lower case) that units are said to go to, or whose station is named: "units responding to <town>",
    "10 minute ETA <town>", "<town> station". engine.towns_said() leaves a town after "to" out (a hospital, a train's
    way), so only these: never "transporting to <town>", "a train to <town>"."""
    out = set()
    for t in ours:
        if not t:
            continue
        n = re.escape(str(t))
        rx = rf"\b(?:respond(?:ing)?|dispatched|eta)(?: (?:in)?to| for| at)?[ ,]+{n}\b|\b{n} (?:train )?station\b(?! house)"
        if any(re.search(rx, x or "", re.I) for x in texts):
            out.add(str(t).lower())
    return out


def label(what: str) -> str:
    return LABELS.get(what or "", "")


def reason(why: str) -> str:
    """The stored reason in words; "" for none (or one a later release wrote)."""
    key, _, v = str(why or "").partition(":")
    return REASONS.get(key, "").format(v)


def shown(e: dict) -> dict:
    """The API's fields of a stored event: {"concerns": {what, label, why} | None}."""
    what = e.get("concerns") or ""
    return {"concerns": {"what": what, "label": label(what), "why": reason(e.get("concerns_why"))} if what in LABELS else None}
