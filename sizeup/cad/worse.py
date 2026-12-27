"""An open call that turns into something worse (a page or the feed saying so): the ONE place that decides it, and what
is written when it did. Read by the app's alerts (sizeup/push/sources.py: the call's alert sounds again) and the
console (static/cad.js, radio.js).

    worse      a step the call did not already have: a structure / working fire (on a call that isn't one), a second or
               higher alarm, a person not breathing / CPR / cardiac arrest, a confirmed gas leak or an explosion on a
               call that was an alarm or an investigation, people trapped. Nothing else: another wording, a detail, a
               lesser type, an alarm or a detector, a negated phrase
    already    the call's type (now and before), the page words already on it, and the steps recorded for it
               (incident_worse): one step is announced once, whoever says it, across restarts and handovers
    never      a closed call, a notice, a drill, another department's call (mutual aid, a town that isn't ours), a page
               that is old (a replay, a backlog), or heard badly (stt_quality)

Nothing here sends anything, and nothing goes to ntfy."""
from __future__ import annotations

import json
import re

from sizeup.cad import pagenest
from sizeup.dispatch import INCIDENT_TYPES, SUFFIX, _norm
from sizeup.stt_quality import assess

# step -> what is said of it; the first of a call's new steps is the one its type follows
STEPS = {"fire": "Structure fire", "alarm2": "2nd alarm", "alarm3": "3rd alarm", "alarm4": "4th alarm",
         "alarm5": "5th alarm", "arrest": "Not breathing", "gas": "Gas leak", "explosion": "Explosion",
         "trapped": "People trapped"}
ALARM_OR_INVEST = ("ALARM", "INVEST")          # a gas leak or an explosion is worse only on one of these
NEVER_TYPES = ("MA", "DRILL", "NOTIF")
FRESH_S = 15 * 60.0                            # a page older than this is no news (a replay, a backlog)
PERSON_S = 4 * 3600.0                          # a person retyping a call older than this is putting the record right
OPEN = ("queued", "pending", "active")

SCHEMA = ("CREATE TABLE IF NOT EXISTS incident_worse (incident_id INTEGER NOT NULL, step TEXT NOT NULL, "
          "at REAL NOT NULL, label TEXT NOT NULL DEFAULT '', told INTEGER NOT NULL DEFAULT 0, undone_at REAL, "
          "PRIMARY KEY (incident_id, step))")

_PHRASES = {name: phrases for name, _, phrases in INCIDENT_TYPES}
# "10 75" / "1075" is a working fire, never a house number before its street
_NO_STREET = rf"(?!(?: [a-z]+){{0,4}} {SUFFIX}\b)"


def _phrases(names) -> str:
    return "|".join(p + _NO_STREET if p[0].isdigit() else re.escape(p) for n in names for p in _PHRASES[n])


_KIND = {kind: words for kind, words, _ in pagenest.EMERGENCY}
_WORKING = re.compile(rf"\b(?:{_phrases(['Working fire'])})\b")
_FIRE = re.compile(rf"\b(?:{_phrases(['Working fire', 'Structure fire'])})\b")
_ARREST = re.compile(r"\b(?:cardiac arrest|not breathing|isn t breathing|stopped breathing|no longer breathing|cpr)\b")
_GAS = re.compile(r"\b(?:" + "|".join(p for p in _PHRASES["Gas leak"] if p.endswith("leak"))
                  + r")\b(?! (?:detector|detection|alarm))")
# (pagenest's "blast" left out: speech-to-text hears it in a street's name, and here it would sound a phone)
_EXPLOSION = re.compile(r"\b(?:explosion|explod\w*)\b")
_TRAPPED = _KIND["entrapment"]
_ALARM_LEVEL = re.compile(r"\b(?P<n>second|2nd|third|3rd|fourth|4th|fifth|5th) alarm\b"
                          r"(?! (?:activation|system|panel|reset|today|of the day|sounding|at this))")
_LEVELS = {"second": "alarm2", "2nd": "alarm2", "third": "alarm3", "3rd": "alarm3", "fourth": "alarm4",
           "4th": "alarm4", "fifth": "alarm5", "5th": "alarm5"}
# said after the words: it is over, or it wasn't
_TAKEN_BACK = re.compile(r"^(?: (?:is|was|has been))?(?: now)? (?:out|extinguished|cancelled|canceled|unfounded|ruled out)\b")
_UNSURE = re.compile(r"\b(?:possible|possibly|suspected|potential|odor of|smell of)(?: [a-z]+)? $")
_NOT_OURS = re.compile(r"\b(?:mutual aid|stand ?by|relocat\w*|cover assignment|fast team)\b")
_PRACTICE = re.compile(r"\b(?:drill|test|testing|exercise|training)\b")
_NOT_PEOPLE = re.compile(r"\b(?:animal|bird|cat|dog|deer|raccoon|squirrel|water)s?(?: is| are)? $")


def _said(pattern, text: str, unsure: bool = False):
    """The first time pattern is said and not negated, taken back (unsure: or only possible). None."""
    for m in pattern.finditer(text):
        before = text[:m.start()]
        if pagenest.NEGATED.search(before) or _TAKEN_BACK.search(text[m.end():]) or (unsure and _UNSURE.search(before)):
            continue
        return m
    return None


def word_steps(text: str) -> dict[str, str]:
    """{step: its label} that a page's words say (one page, without its "60 Control page 14:31:" head)."""
    t = _norm(text)
    for skip in (pagenest.ALARMS, pagenest.AGENCY, pagenest.APPARATUS_SAID):
        t = skip.sub(" , ", t)
    out: dict[str, str] = {}
    if _said(_FIRE, t):
        out["fire"] = "Working fire" if _said(_WORKING, t) else STEPS["fire"]
    for m in _ALARM_LEVEL.finditer(t):
        if not pagenest.NEGATED.search(t[:m.start()]):
            step = _LEVELS[m["n"]]
            out[step] = STEPS[step]
    m = _said(_ARREST, t)
    if m:
        out["arrest"] = {"cpr": "CPR", "cardiac arrest": "Cardiac arrest"}.get(m[0], STEPS["arrest"])
    if _said(_GAS, t, unsure=True):
        out["gas"] = STEPS["gas"]
    if _said(_EXPLOSION, t, unsure=True):
        out["explosion"] = STEPS["explosion"]
    m = _said(_TRAPPED, t, unsure=True)
    if m and not _NOT_PEOPLE.search(t[:m.start()]):
        out["trapped"] = STEPS["trapped"]
    return out


def type_steps(typ: str, sub: str) -> dict[str, str]:
    """{step: its label} a type and subtype say by themselves."""
    if typ == "STRU":
        return {"fire": STEPS["fire"]}
    if typ == "HAZARD" and sub in ("GAS-LEAK", "GAS-LINE"):
        return {"gas": STEPS["gas"]}
    if (typ, sub) == ("ALS", "ECHO"):
        return {"arrest": "Cardiac arrest"}
    if (typ, sub) == ("MVA", "EXTRI"):
        return {"trapped": STEPS["trapped"]}
    return {}


def follow(typ: str, sub: str, new: dict, said: str = "") -> tuple[str, str] | None:
    """The type and subtype the call takes for these new steps, None: it keeps its own. said: the page's own
    structure fire subtype."""
    if "fire" in new:
        return None if typ == "STRU" else ("STRU", said)
    if "gas" in new and typ in ALARM_OR_INVEST:
        return ("HAZARD", "GAS-LEAK")
    if "arrest" in new and typ in ("", "BLS", "SERVICE", *ALARM_OR_INVEST):
        return ("ALS", "")
    if "trapped" in new and typ == "MVA" and sub != "EXTRI":
        return ("MVA", "EXTRI")
    return None


def page_lines(store, inc: dict) -> list[str]:
    """The page words already on the call: its timeline's and its remarks'."""
    rows = store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'tones'", (inc["id"],))
    lines = [r["text"] for r in rows] + str(inc.get("remarks") or "").split("\n")
    return pagenest.transcript([x for x in lines if pagenest.PAGE_HEAD.match(x)])


def known(store, inc: dict) -> set[str]:
    """The steps the call already has."""
    out = set(type_steps(inc["type"], inc["subtype"]))
    for line in page_lines(store, inc):
        out |= set(word_steps(line))
    out |= {r["step"] for r in store.q("SELECT step FROM incident_worse WHERE incident_id = ?", (inc["id"],))}
    return out


def ours(store, inc: dict, typ: str) -> bool:
    """A call of ours, not a notice or a drill: what may be announced."""
    from sizeup.cad.sources import own_towns
    if inc["status"] not in OPEN or inc["type"] in NEVER_TYPES or typ in NEVER_TYPES:
        return False
    if str(inc.get("type_note") or "").lower().startswith("mutual aid") or store.one(
            "SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'tones' AND text LIKE 'Mutual aid: %'",
            (inc["id"],)):
        return False
    town = store.lists.event_town(inc)
    if town and town.lower() not in own_towns() and "AIRPORT" not in (inc["type"], typ):
        return False
    return not store.notice(inc["id"])


def newly(store, inc: dict, found: dict, typ: str) -> dict[str, str]:
    """Of the steps found, the ones that make this open call worse, in STEPS' order. typ: the type it would now have."""
    if not found or not ours(store, inc, typ):
        return {}
    have = known(store, inc)
    return {k: found[k] for k in STEPS if k in found and k not in have
            and (k not in ("gas", "explosion") or inc["type"] in ALARM_OR_INVEST)}


def label(new: dict) -> str:
    words = list(new.values())
    return ", ".join([words[0], *(w if w == "CPR" else w[0].lower() + w[1:] for w in words[1:])])


def seen(db, iid: int, steps: dict, at: float) -> None:
    """Steps the call has without their being announced."""
    for step, said in steps.items():
        db.execute("INSERT OR IGNORE INTO incident_worse (incident_id, step, at, label, told) VALUES (?, ?, ?, ?, 0)",
                   (iid, step, at, said))


def record(store, db, inc: dict, new: dict, at: float, by: str, operator: str) -> None:
    """Inside the transaction that changes the call: the announcement, the upgrade, its timeline line and, for an
    automatic one (by: county | radio), its one-click undo."""
    iid, said = inc["id"], label(new)
    for step in new:
        db.execute("INSERT OR IGNORE INTO incident_worse (incident_id, step, at, label, told) VALUES (?, ?, ?, ?, 1)",
                   (iid, step, at, said))
    db.execute("INSERT OR REPLACE INTO incident_upgrades (incident_id, at) VALUES (?, ?)", (iid, at))
    text = f"Now: {said}"
    store._event(db, iid, "auto" if by else "edit", text, operator, at=at)
    eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    if by and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'auto_steps'").fetchone():
        before = json.dumps({"type": inc["type"], "subtype": inc["subtype"], "emergency": inc["emergency"], "at": at})
        db.execute("INSERT INTO auto_steps (incident_id, at, made_at, kind, source, ref, text, event_id) "
                   "VALUES (?, ?, ?, 'worse', ?, ?, ?, ?)", (iid, at, at, by, before, text, eid))


def told(store, ids: list[int]) -> dict[int, dict]:
    """{event id: {at, label}}: the latest announcement standing on each of those."""
    if not ids:
        return {}
    rows = store.q("SELECT incident_id, at, label FROM incident_worse WHERE told = 1 AND undone_at IS NULL AND "
                   "incident_id IN (SELECT value FROM json_each(?)) ORDER BY at", (json.dumps(list(ids)),))
    return {r["incident_id"]: {"at": r["at"], "label": r["label"]} for r in rows}


def _hand_typed(store, sources, inc: dict) -> bool:
    return inc["source"] == "manual" or "type" in sources.manual(inc["id"])


def undo(cad, inc: dict, step: dict, operator: str) -> None:
    """The one-click undo of an automatic "Now: ...": the call's type as it was (a person's from then on) and the
    announcement taken back. The step stays said: it is never announced again."""
    store = cad.store
    before = json.loads(step["ref"])
    back = {k: before[k] for k in ("type", "subtype", "emergency") if before[k] != inc[k]}
    if back:
        if not (before["type"] or inc["status"] == "queued"):
            back.pop("type", None)                     # (an accepted call keeps a type)
            back.pop("subtype", None)
        store.update_incident(inc["id"], back, operator, announce=False)
        cad.sources.mark_manual(inc["id"], ["type"], operator)
    with store.tx() as db:
        db.execute("UPDATE incident_worse SET undone_at = ? WHERE incident_id = ? AND at = ? AND told = 1",
                   (store.clock(), inc["id"], before["at"]))


def on_page(cad, iid: int, incident, f: dict) -> None:
    """A page's words on an open call (incident: the monitor's; f: the page's own fields)."""
    store = cad.store
    inc = store.incident(iid)
    if str(f.get("type_note") or "").lower().startswith("mutual aid"):
        return
    now = store.clock()
    texts = list(getattr(incident, "page_text", None) or [])
    starts = list(getattr(incident, "page_starts", None) or []) or [incident.opened] * len(texts)
    found: dict[str, str] = {}
    for text, start in zip(texts, starts):
        t = _norm(text)
        if now - start <= FRESH_S and not assess(text) and not _NOT_OURS.search(t) and not _PRACTICE.search(t):
            found.update(word_steps(text))
    said = f.get("subtype") or "" if f.get("type") == "STRU" else ""
    apply(cad, inc, found, "radio", "Paging", said=said)


def apply(cad, inc: dict, found: dict, by: str, operator: str, said: str = "") -> None:
    """The steps found, written on the call: announced when they make it worse, its type following unless a person
    set it (then only the announcement)."""
    store = cad.store
    iid = inc["id"]
    if store.one("SELECT 1 AS x FROM page_merges WHERE card_id = ? AND nested = 1", (iid,)):
        return                     # (a card shown inside another call: not surely its own words)
    new = newly(store, inc, found, inc["type"])
    if not new:
        return
    fields: dict = {}
    if not _hand_typed(store, cad.sources, inc):
        to = follow(inc["type"], inc["subtype"], new, said)
        if to:
            fields = {"type": to[0], "subtype": to[1], "type_note": ""}
        if not inc["emergency"]:
            fields["emergency"] = 1
    store.update_incident(iid, fields, operator, log=False, worse=new, by=by)


def follow_card(cad, inc: dict, card: dict, lines) -> None:
    """A page's own card folded into the call it was about: what it said the phones heard with the card, so the call's
    type follows and nothing is said again."""
    store = cad.store
    found = type_steps(card.get("type") or "", card.get("subtype") or "")
    for line in pagenest.transcript(lines):
        found.update(word_steps(line))
    if not found or not ours(store, inc, inc["type"]):
        return
    with store.tx() as db:
        seen(db, inc["id"], found, store.clock())
    if _hand_typed(store, cad.sources, inc):
        return
    if inc["type"] not in ALARM_OR_INVEST:
        found = {k: v for k, v in found.items() if k not in ("gas", "explosion")}
    to = follow(inc["type"], inc["subtype"], found, card.get("subtype") or "" if card.get("type") == "STRU" else "")
    if to:
        store.update_incident(inc["id"], {"type": to[0], "subtype": to[1], "type_note": ""}, "Paging", log=False,
                              announce=False)
