"""Run cards: event type -> the units to send, in order.

A card is keyed by a TYPE ("STRU") or a TYPE/SUBTYPE ("ALARM/COMM"); for an event the
subtype-specific card wins over the type-only one. A slot is a kind with a count
({"kind": "engine", "count": 3}; "ladder|tower" takes either; "any" takes any apparatus but a chief
officer's car), one named unit ({"unit": "2398"}) or the full department ({"all": "Port Chester FD"}).
The recommendation walks the slots in order and takes the next free unit for each: board order,
regular apparatus before spares, skipping units that can't be dispatched, are committed, or are
already on this event. A unit named on the card is kept for its own slot (a kind slot doesn't
take it). Another department's units (mutual_aid in the data file: Rye's L25, E191) are only sent
by name, never picked by kind. A joint-response department's units (joint_response: Rye Brook's
2662, L30, E14, U42) are direct units: a kind slot takes them after PCFD's own units of that kind,
and first when the event is in their town (their call). A slot it can't fill is reported
("no ladder/tower available"), never filled with something else. Other agencies' units (EMS, PD,
utilities: response "agency") are never on a card, by kind or by name: they are attached to an
event when they show up.

Full department (user, 2026-10-08: "in the run cards we need full department response to be an option for
PCFD units"): {"all": "Port Chester FD"}, at most one per card, takes every free PCFD apparatus on the boards
that no earlier slot took, in the same order as a kind slot (regular before spares; board order or nearest
first). PCFD apparatus is what "All PCFD" on the dispatch box ticks (Lists.department_apparatus): fire units
of the full_response_kinds, not Rye Brook's (joint), not mutual aid, never EMS, PD or an agency, never a
code-only unit. A unit named on the card is left for its own slot. The recommendation says "full" and the
console ticks "Full department response", so the dispatch says that instead of each unit.
Stored as kind "all" with the department in the unit column (no schema change).

Remarks (#87): a card may carry a line for the dispatcher ("Staging: Airport Command Post / EOC, 1 Airport
Emergency Staging Way"), shown with the recommendation and on the card; never spoken.

Confirmed (#105): a data-file card marked "confirmed" is the department's own policy (the airport's Alert 2 and
Alert 3, 2026-10-13), seeded as not a default (no "not PCFD policy" banner for it) and replacing an unedited
default under its key; cards() says so ("confirmed") while the card still matches the file. Reset puts it back.

Nearest first (user, 2026-10-07: "can we use the location information of where these apparatus are
normally to recommend certain ones based on proximity to the next call?"): given where each rig is
now (sizeup/cad/mapview.py locate(): its station, on its way home from a call it just cleared, or a
live AVL fix) and the event's map point, a kind slot takes the free units of that kind by estimated
arrival (sizeup/cad/eta.py) instead of board order. The policy order stays on top: the event's joint
town's units, then PCFD's, then other joint units; regular apparatus before spares. Units whose
place is unknown (no home station) come after those with one, in board order; equal estimates keep
board order (several engines share a house). With no stations set, no map point on the event, or
Settings > Dispatch "run card order", the result is exactly the board order. Each unit carries its
estimate and why ("~2 min est. · returning from 26-000004"); named units stay as named.

The default cards come from data/cad_lists.json (run_cards). They are a stand-in so the console
works on day one, NOT PCFD policy: the page says so until each card has been edited.
"""

from __future__ import annotations

import re

from sizeup.cad import airport, eta
from sizeup.cad.lists import ANY_KIND, key
from sizeup.cad.store import CadError, Store

MAX_SLOTS, MAX_COUNT = 20, 10
MAX_REMARKS = 300
ALL = "all"          # the full-department slot's key, and its kind in run_card_slots


def seed(store: Store, fill: bool = False) -> int:
    """The default cards, once (an empty table). Edited cards are never overwritten. fill: add
    the defaults whose key has no card yet (after a migration replaced the old defaults)."""
    rows = {r["type"]: r for r in store.q("SELECT id, type, is_default FROM run_cards")}
    have = set(rows)
    if have and not fill:
        return 0
    cards = [c for c in store.lists.run_cards if c["type"] not in have]
    # A card the department confirmed since replaces the stand-in seeded under its key, if nobody edited it (#105).
    by_key = {c["type"]: c for c in cards_db(store)}
    renew = [c for c in store.lists.run_cards if c.get("confirmed") and c["type"] in have and rows[c["type"]]["is_default"]
             and (by_key[c["type"]]["slots"] != [normal(s) for s in c["slots"]] or by_key[c["type"]]["remarks"] != c.get("remarks", ""))]
    if not cards and not renew:
        return 0
    with store.tx() as db:
        base = db.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM run_cards").fetchone()[0]
        for k, c in enumerate(cards, base):
            cid = db.execute("INSERT INTO run_cards (type, spoken, is_default, sort, remarks) VALUES (?, '', ?, ?, ?)",
                             (c["type"], 0 if c.get("confirmed") else 1, k, c.get("remarks", ""))).lastrowid
            _write_slots(db, cid, c["slots"])
        for c in renew:
            cid = rows[c["type"]]["id"]
            db.execute("UPDATE run_cards SET spoken = '', is_default = 0, remarks = ? WHERE id = ?", (c.get("remarks", ""), cid))
            _write_slots(db, cid, c["slots"])
    return len(cards) + len(renew)


def _write_slots(db, cid: int, slots: list[dict]) -> None:
    db.execute("DELETE FROM run_card_slots WHERE card_id = ?", (cid,))
    for pos, s in enumerate(slots):
        row = (ALL, 1, s[ALL]) if s.get(ALL) else (s.get("kind", ""), int(s.get("count", 1)), s.get("unit", ""))
        db.execute("INSERT INTO run_card_slots (card_id, pos, kind, count, unit) VALUES (?, ?, ?, ?, ?)", (cid, pos, *row))


def normal(s: dict) -> dict:
    """A slot as cards() gives it (and the settings file holds it): {"all"}, {"unit"} or {"kind", "count"}."""
    if s.get(ALL):
        return {ALL: s[ALL]}
    if s.get("unit"):
        return {"unit": s["unit"]}
    return {"kind": s["kind"], "count": int(s.get("count", 1))}


def cards_db(store: Store) -> list[dict]:
    """The cards as the database holds them: type, spoken, is_default, remarks, slots."""
    out = store.q("SELECT * FROM run_cards ORDER BY sort, id")
    slots = store.q("SELECT * FROM run_card_slots ORDER BY card_id, pos")
    for c in out:
        c["is_default"] = bool(c["is_default"])
        c["slots"] = [normal({ALL: s["unit"]} if s["kind"] == ALL else s) for s in slots if s["card_id"] == c["id"]]
    return out


def cards(store: Store) -> list[dict]:
    out = cards_db(store)
    L = store.lists
    given = {c["type"]: c for c in L.run_cards if c.get("confirmed")}
    for c in out:
        typ, _, sub = c["type"].partition("/")
        c["label"] = L.type_label(typ, sub)
        c["phrase"] = c["spoken"] or L.phrase(typ, sub)      # what the dispatch will say
        g = given.get(c["type"])                               # the department's own card, as long as it matches (#105)
        c["confirmed"] = g["confirmed"] if g and not c["spoken"] and c["slots"] == [normal(s) for s in g["slots"]] else ""
    return out


def card(store: Store, k: str) -> dict | None:
    return next((c for c in cards(store) if c["type"] == k), None)


def resolve(store: Store, typ: str, subtype: str = "") -> dict | None:
    """The card for an event: TYPE/SUBTYPE if there is one, else TYPE, else none."""
    by = {c["type"]: c for c in cards(store)}
    return (by.get(key(typ, subtype)) if subtype else None) or by.get(typ)


def validate_slots(store: Store, slots) -> list[dict]:
    if not isinstance(slots, list) or not slots or len(slots) > MAX_SLOTS:
        raise CadError(f"slots: a list of 1 to {MAX_SLOTS}")
    by_name = {u["name"]: u for u in store.units()}
    L = store.lists
    kinds = L.card_kinds
    out = []
    for i, s in enumerate(slots):
        if not isinstance(s, dict):
            raise CadError(f"slots[{i}]: an object")
        if ALL in s:
            if s[ALL] not in L.departments:
                raise CadError(f"slots[{i}].all: {' or '.join(L.departments)}")
            if any(ALL in x for x in out):
                raise CadError("one full department per card")
            out.append({ALL: s[ALL]})
            continue
        if s.get("unit"):
            if str(s["unit"]) not in by_name:
                raise CadError(f"slots[{i}]: no unit {s['unit']!r}")
            if by_name[str(s["unit"])]["response"] == "agency":
                raise CadError(f"slots[{i}]: {s['unit']} is another agency's unit: never on a run card "
                               "(attach it to the event when it shows up)")
            out.append({"unit": str(s["unit"])})
            continue
        ks = str(s.get("kind", "")).split("|")
        if ks != [ANY_KIND] and not all(k in kinds for k in ks):
            raise CadError(f"slots[{i}].kind: {ANY_KIND}, or one or more of {', '.join(kinds)} joined by | "
                           "(EMS, PD and agencies are never on a run card; code-only units and mutual-aid "
                           "requests only by name)")
        try:
            n = int(s.get("count", 1))
        except (TypeError, ValueError):
            raise CadError(f"slots[{i}].count: a number") from None
        if not 1 <= n <= MAX_COUNT:
            raise CadError(f"slots[{i}].count: 1 to {MAX_COUNT}")
        out.append({"kind": "|".join(ks), "count": n})
    return out


def check_key(store: Store, k: str) -> str:
    """TYPE or TYPE/SUBTYPE, a pair the type -> subtype map allows (no ALS/BOMB card)."""
    try:
        typ, sub = store.lists.check_key((k or "").strip())
    except ValueError as e:
        raise CadError(f"run card {(k or '').strip()}: {e}") from None
    return key(typ, sub)


def save(store: Store, k: str, slots, spoken: str = "", rename_from: str = "", remarks: str = "") -> dict:
    """Add or edit one card (k = TYPE or TYPE/SUBTYPE). An edited card is no longer a default. A card
    kept under a pair the map no longer allows can still have its units edited (not a new key)."""
    k = (k or "").strip()
    if (rename_from and rename_from != k) or card(store, k) is None:
        k = check_key(store, k)
    slots = validate_slots(store, slots)
    spoken = (spoken or "").strip()[:120]
    remarks = " ".join((remarks or "").split())[:MAX_REMARKS]
    old = card(store, rename_from or k)
    if rename_from and old is None:
        raise CadError(f"no run card {rename_from!r}")
    if old is not None and old["type"] != k and card(store, k):
        raise CadError(f"a run card for {k} already exists")
    with store.tx() as db:
        if old is None:
            sort = (db.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM run_cards").fetchone()[0])
            cid = db.execute("INSERT INTO run_cards (type, spoken, is_default, sort, remarks) VALUES (?, ?, 0, ?, ?)",
                             (k, spoken, sort, remarks)).lastrowid
        else:
            cid = old["id"]
            db.execute("UPDATE run_cards SET type = ?, spoken = ?, is_default = 0, remarks = ? WHERE id = ?",
                       (k, spoken, remarks, cid))
        _write_slots(db, cid, slots)
    return card(store, k)


def default_card(store: Store, k: str) -> dict | None:
    return next((c for c in store.lists.run_cards if c["type"] == k), None)


def reset(store: Store, k: str) -> dict:
    """One card back to the data file's default (is_default again)."""
    d = default_card(store, k)
    if d is None:
        raise CadError(f"no default run card for {k}: delete it instead")
    c = card(store, k)
    with store.tx() as db:
        dflt = 0 if d.get("confirmed") else 1            # the department's own card is no stand-in (#105)
        if c is None:
            sort = db.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM run_cards").fetchone()[0]
            cid = db.execute("INSERT INTO run_cards (type, spoken, is_default, sort, remarks) VALUES (?, '', ?, ?, ?)",
                             (k, dflt, sort, d.get("remarks", ""))).lastrowid
        else:
            cid = c["id"]
            db.execute("UPDATE run_cards SET spoken = '', is_default = ?, remarks = ? WHERE id = ?", (dflt, d.get("remarks", ""), cid))
        _write_slots(db, cid, d["slots"])
    return card(store, k)


def reset_all(store: Store) -> None:
    """Every card back to the defaults: added cards removed, edited ones restored."""
    with store.tx() as db:
        db.execute("DELETE FROM run_cards")
    seed(store)


def replace_all(store: Store, new: list[dict]) -> None:
    """The cards from a settings import (checked first by the caller)."""
    with store.tx() as db:
        db.execute("DELETE FROM run_cards")
        for k, c in enumerate(new):
            cid = db.execute("INSERT INTO run_cards (type, spoken, is_default, sort, remarks) VALUES (?, ?, ?, ?, ?)",
                             (c["type"], c.get("spoken", ""), int(bool(c.get("is_default"))), k,
                              str(c.get("remarks") or "")[:MAX_REMARKS])).lastrowid
            _write_slots(db, cid, c["slots"])


def delete(store: Store, k: str) -> None:
    c = card(store, k)
    if c is None:
        raise CadError(f"no run card {k!r}")
    with store.tx() as db:
        db.execute("DELETE FROM run_cards WHERE id = ?", (c["id"],))


def describe(slot: dict) -> str:
    if slot.get(ALL):
        return "full department"
    if slot.get("unit"):
        return slot["unit"]
    return f"{slot['count']} × {slot['kind'].replace('|', '/')}"


def _kinds_text(slot: dict) -> str:
    """For "no ... available": 'ladder/tower', 'apparatus' (an any slot)."""
    return "apparatus" if slot["kind"] == ANY_KIND else slot["kind"].replace("|", "/")


def estimates(units: list[dict], where: dict | None, inc: dict | None, params: eta.Params | None = None,
              road=None) -> dict[int, dict]:
    """unit id -> {eta_s (None: unknown), eta ("~3 min est." or ''), reason, how ("road" | "line" | "")} for the
    given units: from where each is now (mapview.locate) to the event's map point. road({code: [lon, lat]}, to, inc,
    quarters={code: its station, for those in quarters}) -> {code: (drive s, metres) | None} (sizeup/cad/routes.py
    Routes.to_one, #360): by road when every one of them is on the roads ("~3 min est. · 1.2 mi · from ..."), plus
    turnout from quarters; one on the roads with no way (None:
    closed in, only by a parkway, over 30 min) has no estimate and goes after the rest; else the straight-line
    model (eta.py) for all of them (the nearest-first order never compares the two)."""
    p = params or eta.Params()
    to = [inc["lon"], inc["lat"]] if inc and inc.get("lat") is not None and inc.get("lon") is not None else None
    by_road: dict = {}
    if road is not None and to is not None:
        origins = {u["name"]: (where or {})[u["name"]]["ll"] for u in units if (where or {}).get(u["name"])}
        quarters = {k: where[k].get("station") or "" for k in origins if not where[k].get("on_road")}
        try:
            by_road = road(origins, to, inc, quarters=quarters) or {}
        except Exception:  # noqa: BLE001 - the straight line then
            by_road = {}
        if any(k not in by_road for k in origins):
            by_road = {}            # one model for all of them: never road times ranked against straight-line ones
    out = {}
    for u in units:
        loc = (where or {}).get(u["name"])
        if loc is None:
            out[u["id"]] = {"eta_s": None, "eta": "", "reason": "station not set", "how": ""}
        elif to is None:
            out[u["id"]] = {"eta_s": None, "eta": "", "reason": loc["label"], "how": ""}
        elif u["name"] in by_road and by_road[u["name"]] is None:
            out[u["id"]] = {"eta_s": None, "eta": "", "reason": f"no way by road · {loc['label']}", "how": "road"}
        elif u["name"] in by_road:
            drive, metres = by_road[u["name"]]
            s = drive + (0.0 if loc["on_road"] else p.turnout_min * 60.0)
            out[u["id"]] = {"eta_s": round(s), "eta": eta.text(s), "how": "road",
                            "reason": f"{eta.text(s)} · {eta.miles(metres)} · {loc['label']}"}
        else:
            s = eta.eta_s(loc["ll"], to, p, from_quarters=not loc["on_road"])
            out[u["id"]] = {"eta_s": round(s), "eta": eta.text(s), "reason": f"{eta.text(s)} · {loc['label']}", "how": "line"}
    return out


def recommend(store: Store, typ: str, subtype: str = "", incident_id: int | None = None,
              where: dict | None = None, params: eta.Params | None = None, road=None,
              read_as: tuple[str, str] | None = None) -> dict:
    """{"units": [unit + "slot", "eta_s", "eta", "reason"], "unfilled": ["no ladder/tower available"],
    "card": key or None, "order": {by: nearest|card, note}, "others": {unit id: estimate} (the other free
    units with an estimate: hints for adding one by hand), "full": the department a full-department slot
    calls ('' = none: the console ticks "Full department response" for it)}.
    Units already on this event count toward their slots (a second alarm adds, it doesn't repeat).
    No card for the type: no units and a note, never an error (the operator adds units by hand).
    where: unit code -> mapview.locate() (None: nobody's place is known: board order);
    params: the ETA settings (eta.Params; its order "card" keeps board order, estimates still shown);
    road: estimates by road where there is a way (estimates(), #360);
    read_as: the TYPE/SUBTYPE whose card is read, where not the event's own (co_stand_in)."""
    L = store.lists
    p = params or eta.Params()
    c = resolve(store, *(read_as or (typ, subtype)))
    units = [u for u in store.units() if not u.get("placeholder")]    # a department placeholder: never on a card
    # a rig only assumed on another call (fulldept.py) is free for this one
    units = [dict(u, incident_id=None, status=L.free_for(u["name"], u["board"]))
             if u.get("assumed") and u["incident_id"] != incident_id else u for u in units]
    on_here = [u for u in units if incident_id is not None and u["incident_id"] == incident_id]
    inc = store.incident(incident_id) if incident_id is not None else None
    from sizeup.cad.mapview import is_placeholder               # (here: mapview imports nothing of this module's)
    free = [u for u in units if u["status"] in L.free and u["incident_id"] is None
            and not is_placeholder(u, L)]                           # a department placeholder is never offered (#384)
    est = estimates(free, where, inc, p, road)
    located = inc is not None and inc.get("lat") is not None and inc.get("lon") is not None
    nearest = p.order == "nearest" and located and where is not None
    order = {"by": "nearest" if nearest else "card",
             "note": "" if nearest else "run card order (Settings > Dispatch)" if p.order != "nearest"
             else "no map point on the event: run card order" if not located else ""}
    others = {u["id"]: est[u["id"]] for u in free if u["response"] != "agency" and est[u["id"]]["eta"]}   # the add list's hints
    if c is None:
        what = L.type_label(typ, subtype) or "this event"
        return {"card": None, "card_label": "", "units": [], "unfilled": [], "already": [u["name"] for u in on_here],
                "note": f"No run card for {what}: add units by hand", "joint_call": "", "order": order, "others": others,
                "full": "", "remarks": ""}
    town = L.joint_call(inc) if inc is not None else ""

    def rank(u: dict) -> int:          # the event's joint town's units, then PCFD's, then other joint units
        jt = L.joint_town(u["name"])
        return 0 if town and jt == town else (1 if not jt else 2)

    def near(u: dict) -> tuple:        # nearest first; unknown places after, in board order
        s = est[u["id"]]["eta_s"] if nearest else None
        return (0, s) if s is not None else (1, 0)
    free.sort(key=lambda u: (rank(u), u["spare"], *near(u), u["sort"]))   # regular apparatus before spares
    named = {s["unit"] for s in c["slots"] if s.get("unit")}
    taken: set[int] = set()
    picks, unfilled = [], []

    def ours(u: dict) -> bool:         # the full department's: PCFD apparatus on the boards, not named on the card
        return L.department_apparatus(u) and u["name"] not in named and bool(u["board"])
    for slot in c["slots"]:
        if slot.get(ALL):                              # every free one of the department's apparatus left
            there = [u for u in on_here if ours(u)]
            taken.update(u["id"] for u in there)
            got = [u for u in free if u["id"] not in taken and ours(u)]
            taken.update(u["id"] for u in got)
            picks += [dict(u, slot=describe(slot), **est[u["id"]]) for u in got]
            if not got and not there:
                unfilled.append(f"no {slot[ALL]} apparatus available")
            continue
        if slot.get("unit"):
            want = [u for u in units if u["name"] == slot["unit"]]
            need, match = 1, (lambda u, n=slot["unit"]: u["name"] == n)
        else:
            kinds = L.any_kinds if slot["kind"] == ANY_KIND else slot["kind"].split("|")
            need, match = slot["count"], (lambda u, ks=kinds: u["kind"] in ks and u["response"] == "fire"
                                          and u["name"] not in named)
            want = None
        for u in on_here:                              # already there: fills the slot
            if need and u["id"] not in taken and match(u):
                taken.add(u["id"])
                need -= 1
        for u in free:
            if need and u["id"] not in taken and match(u) and u["response"] != "agency":
                taken.add(u["id"])
                picks.append(dict(u, slot=describe(slot), **est[u["id"]]))
                need -= 1
        if need:
            if slot.get("unit"):
                u = want[0] if want else None
                why = "not on the boards" if u is None else "another agency's unit: attach it" if u["response"] == "agency" else (
                    f"committed to {u['incident_number']}" if u["incident_id"] else
                    L.name("unit_statuses", u["status"]).lower())
                unfilled.append(f"{slot['unit']} not available ({why})")
            else:
                unfilled.append(f"no {_kinds_text(slot)} available" if need == slot["count"]
                                else f"only {slot['count'] - need} of {slot['count']} {_kinds_text(slot)} available")
    return {"card": c["type"], "card_label": c["label"], "units": picks, "unfilled": unfilled,
            "already": [u["name"] for u in on_here], "note": "", "joint_call": town, "order": order,
            "others": {k: v for k, v in others.items() if k not in taken},
            "full": next((s[ALL] for s in c["slots"] if s.get(ALL)), ""), "remarks": c.get("remarks", "")}


# "CO alarm negative symptoms" / "no symptoms" / "with symptoms". A negation counts only directly before the symptoms
# word, in the same clause, and alone ("not negative symptoms" is none); every other mention of symptoms is a positive one
_NOT = r"(?:no|nobody|none|not|negative|without|denies|denying)"
CO_NEGATED = re.compile(rf"\b{_NOT}(?: (?:one|is|are|has|have|any|anyone|other|reported|reporting|having|experiencing|with|"
                        r"for|of|co|patients?|persons?|occupants?|residents?|signs? (?:or|and|of)))* $")
CO_MENTION = re.compile(r"\b(?:a?symptomatic|symptoms( negative$)?)\b")


def co_symptoms(text: str) -> str:
    """"CO-YES", "CO-NO" or "" (no word of symptoms) from a page's words. Any positive mention wins."""
    no = False
    for clause in re.split(r"[,.;:!?]+", (text or "").lower()):
        clause, at = " ".join(clause.split()), 0
        for m in CO_MENTION.finditer(clause):
            before, at = clause[at:m.start()], m.end()
            neg = CO_NEGATED.search(before)
            said = before[:neg.start()] if neg else before
            negations = bool(neg) + bool(m.group(1)) + m.group(0).startswith("asymptomatic")
            if negations != 1 or re.search(rf"\b{_NOT}\b", said):
                return "CO-YES"
            no = True
    return "CO-NO" if no else ""


CO_TYPE, CO_SUBTYPES = "INVEST", ("CO-NO", "CO-YES")


def co_premises(text: str) -> str:
    """The ALARM subtype for the place a CO alarm's words say: "CO-COMM", "CO-RESD", "" (neither said)."""
    t = " " + " ".join((text or "").lower().replace(",", " ").replace(".", " ").split()) + " "
    has = lambda *ws: any(f" {w} " in t for w in ws)
    return "CO-COMM" if has("commercial") else "CO-RESD" if has("residential", "residence") else ""


def co_stand_in(store: Store, typ: str, subtype: str, text: str) -> tuple[str, str] | None:
    """A CO page's type by its symptoms with no run card of its own: the ALARM TYPE/SUBTYPE whose card a "CO alarm"
    page gets (text: the page's words), so it never recommends fewer rigs than one. None: the type's own reading
    (any other type; the department has a card for this one). Which rigs go on CO is the admin's to set."""
    if typ != CO_TYPE or subtype not in CO_SUBTYPES or card(store, key(typ, subtype)):
        return None
    return "ALARM", co_premises(text)


def from_page(incident_type: str, category: str, text: str) -> tuple[str, str, str]:
    """A 60 Control page's parsed type (sizeup/dispatch.py vocabulary) -> (TYPE, SUBTYPE, note).
    Only the obvious ones are mapped; where the page doesn't say (commercial or residential? ALS
    or BLS?) the subtype or type is left blank with a note for the operator, never guessed."""
    from sizeup.dispatch import SUFFIX, UNIT
    t = " ".join((text or "").lower().replace(",", " ").replace(".", " ").split())
    t = " " + " ".join(UNIT.sub(" ", t).split()) + " "     # a unit's name ("Rescue 7") says nothing of the call
    has = lambda *ws: any(f" {w} " in t for w in ws)
    heard = f"page: {incident_type.lower()}" if incident_type and incident_type != "Unknown" else "page"
    ap = airport.heard(text)                   # the airport or an alert level named (#87): an Airport event
    if ap is not None:
        return ap
    if incident_type in ("Working fire", "Structure fire"):
        return "STRU", "", ""
    if incident_type == "Fire alarm":
        if has("residential", "residence"):
            return "ALARM", "RESD", ""
        if has("commercial", "commercial line"):
            return "ALARM", "COMM", ""
        return "ALARM", "", "commercial or residential not stated on the page"
    if incident_type == "CO alarm":
        if said := co_symptoms(text):             # said of the people there: the county's own two types
            return "INVEST", said, ""
        if premises := co_premises(t):
            return "ALARM", premises, ""
        return "ALARM", "", "CO alarm: commercial or residential not stated on the page"
    if incident_type == "Gas leak":           # odor of gas inside / a leak: the department's HAZARD/GAS ("Odor of gas
        return "HAZARD", "GAS", ""            # inside" before the sheet's vocabulary, store.V1_TYPES; its run card)
    if incident_type == "Wires down":
        return "HAZARD", "WIRES", ""
    if incident_type == "Hazmat":
        return "HAZARD", "HAZMAT", ""
    if incident_type == "Brush fire":
        return "BRUSH", "", ""
    if incident_type == "Car fire":
        return "MVF", "TRUCK" if has("truck fire") else ("CAR" if has("car fire", "auto fire") else ""), ""
    if incident_type in ("MVA", "Entrapment"):
        if has("entrapment", "pin job", "trapped", "pinned", "extrication"):
            return "MVA", "EXTRI", ""
        return "MVA", "", ""
    if incident_type == "Rescue":                # (a street's name is no water: "... near Sample River Road")
        t = re.sub(rf"\b[a-z]+\s+{SUFFIX}\b", " ", t)
        if has("water", "marine", "boat", "river", "harbor", "sound", "drowning"):
            return "RESCUE", "WATER", ""
        return "RESCUE", "", ""
    if incident_type in ("Smoke / odor", "Investigation"):
        return "INVEST", "", ""
    if incident_type == "Mutual aid":           # a standby or a cover assignment: MA/STANDBY (#365)
        return "MA", "STANDBY" if has("standby", "stand by", "cover assignment", "coverage") else "", ""
    if incident_type == "Lockout":
        return "SERVICE", "", ""
    if incident_type == "Water condition":
        return "SERVICE", "", "water condition (flooding / leak): pick the subtype"
    if incident_type == "Elevator":
        return "", "", "elevator: rescue or service not clear from the page"
    if category == "ems" or incident_type == "EMS assist":
        if has("als", "a l s", "advanced life support"):
            return "ALS", "", ""
        if has("bls", "b l s", "basic life support"):
            return "BLS", "", ""
        return "", "", f"EMS ({heard}): ALS or BLS not stated on the page"
    return "", "", f"type not recognised ({heard})"
