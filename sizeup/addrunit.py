"""The apartment / suite part of an address (the incident's `unit`), validated and normalised on the server.

A separate field next to the street address: the street address alone is geocoded, matched, keyed and searched; the unit
is only said beside it ("12 Main St, Apt 3B"). The form is a USPS Publication 28 secondary-unit designator (appendix C2)
and an identifier ("Apt 3B", "Ste 200", "Fl 2", "#5"). Commonly typed spellings are taken ("apartment 3b", "suite 200",
"2nd floor", "#5", "Apt. #3B") and stored one way.

    normalize("apt 3b")   -> "Apt 3B"          normalize("#5") -> "#5"          normalize("") -> ""
    normalize("junk!")    -> UnitError (a message fit to show)
    shown("12 Main St", "Apt 3B") -> "12 Main St, Apt 3B"      (a unit the address already ends with is not said twice)
    split_trailing("12 Main St Apt 3B") -> ("12 Main St", "Apt 3B")   only an obvious one; ("text", "") otherwise

Standard library only (shared by the hub and the station).
"""
from __future__ import annotations

import re

# Pub 28 C2: designator -> canonical abbreviation; the ones that stand alone (no identifier needed) are NO_ID.
DESIGNATORS = {
    "apt": "Apt", "apartment": "Apt", "appt": "Apt", "ap": "Apt",
    "bsmt": "Bsmt", "basement": "Bsmt",
    "bldg": "Bldg", "building": "Bldg", "bld": "Bldg",
    "dept": "Dept", "department": "Dept",
    "fl": "Fl", "flr": "Fl", "floor": "Fl",
    "frnt": "Frnt", "front": "Frnt",
    "hngr": "Hngr", "hanger": "Hngr", "hangar": "Hngr",
    "key": "Key",
    "lbby": "Lbby", "lobby": "Lbby",
    "lot": "Lot",
    "lowr": "Lowr", "lower": "Lowr", "lwr": "Lowr",
    "ofc": "Ofc", "office": "Ofc",
    "ph": "Ph", "penthouse": "Ph",
    "pier": "Pier",
    "rear": "Rear",
    "rm": "Rm", "room": "Rm",
    "side": "Side",
    "slip": "Slip",
    "spc": "Spc", "space": "Spc",
    "stop": "Stop",
    "ste": "Ste", "suite": "Ste", "suit": "Ste",
    "trlr": "Trlr", "trailer": "Trlr", "trl": "Trlr",
    "unit": "Unit",
    "uppr": "Uppr", "upper": "Uppr", "upr": "Uppr",
}
NO_ID = frozenset({"Bsmt", "Frnt", "Lbby", "Lowr", "Ofc", "Ph", "Rear", "Side", "Uppr"})
MAX_ID = 10
HINT = "Apt 3B, Unit 4, Ste 200, Fl 2, #5"
_ID = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)*", re.ASCII)
_WORD = re.compile(r"([A-Za-z]+)\.?(?![A-Za-z])")
_ORDINAL_FLOOR = re.compile(r"([0-9]{1,3})(?:st|nd|rd|th)\s+(?:fl|flr|floor)\.?", re.I | re.ASCII)


class UnitError(ValueError):
    """Not a unit we can store: the message says why, in a few words."""


def _ident(raw: str, what: str) -> str:
    ident = raw.strip().strip(".").upper()
    if not ident:
        raise UnitError(f"{what}: needs a number or letter ({HINT})")
    if len(ident) > MAX_ID:
        raise UnitError(f"{what}: {MAX_ID} characters at most")
    if not _ID.fullmatch(ident):
        raise UnitError(f"{what}: letters, numbers and hyphens only ({HINT})")
    return ident


def normalize(text) -> str:
    """The unit as stored ("Apt 3B"), '' for none. UnitError for anything else."""
    t = " ".join(str(text or "").replace(",", " ").split())
    if not t:
        return ""
    if len(t) > 40:
        raise UnitError(f"unit: {MAX_ID} characters after the designator ({HINT})")
    m = _ORDINAL_FLOOR.fullmatch(t)
    if m:
        return f"Fl {_ident(m.group(1), 'unit')}"
    if t.startswith("#"):
        return "#" + _ident(t[1:].lstrip("# "), "unit")
    m = _WORD.match(t)
    desig = DESIGNATORS.get(m.group(1).lower()) if m else None
    if desig is None:
        raise UnitError(f"unit: start with Apt, Unit, Ste, Fl, Rm... or # ({HINT})")
    rest = t[m.end():].strip().lstrip("#").strip()
    if not rest:
        if desig in NO_ID:
            return desig
        raise UnitError(f"unit: {desig} needs a number or letter ({HINT})")
    return f"{desig} {_ident(rest, 'unit')}"


def shown(address: str, unit: str) -> str:
    """'12 Main St' + 'Apt 3B' -> '12 Main St, Apt 3B'; the address alone without a unit, or when it already ends with it."""
    a, u = (address or "").strip(), (unit or "").strip()
    if not u:
        return a
    if not a:
        return u
    flat = lambda x: " " + re.sub(r"[\s,.]+", " ", x).strip().lower()
    if flat(a).endswith(flat(u)) or split_trailing(a)[1] == u:      # (on a word: "Farm 5" does not say "Rm 5")
        return a
    return f"{a}, {u}"


# What split_trailing reads as obvious: a house-numbered address, then one of these (not "Lot", "Key", "Side", "Stop"
# ... which a street or a place can end with) and an identifier, or "#" and one, at the very end.
_CLEAR = frozenset({"Apt", "Unit", "Ste", "Rm", "Fl", "Bldg"})


def split_trailing(text: str) -> tuple[str, str]:
    """An address with its unit typed at the end -> (street address, normalised unit); (text, '') when there is no
    obvious one. Obvious: starts with a house number, no '@' place, ends with Apt / Unit / Ste / Rm / Fl / Bldg or '#'
    and an identifier that normalize() accepts, and a street is left in front. Never raises."""
    t = (text or "").strip()
    if not t or not t[0].isdigit() or "@" in t:
        return t, ""
    parts = re.split(r"[\s,]+", t.rstrip(" ,"))
    for n in (3, 2, 1):                                  # the longest tail that is a unit ("Apt # 3", "Apt 3B", "#5")
        if len(parts) <= n:
            continue
        try:
            unit = normalize(" ".join(parts[-n:]))
        except UnitError:
            continue
        if not unit.startswith("#") and unit.split(" ", 1)[0] not in _CLEAR:
            continue
        street = " ".join(parts[:-n]).strip(" ,")
        if not re.search(r"[A-Za-z]{2}", street) or not re.search(r"\d", street):
            continue                                     # "12 #5": no street name
        return street, unit
    return t, ""
