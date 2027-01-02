"""The v1 shapes of the CAD's objects (#560): a fixed list of fields per object, never the console's blob (whose
sections mirror panels and change with the UI, docs/mobile-api.md section 1.2). Additive within v1: a field may be
added, none removed or renamed. Pure functions over the dicts the CAD already builds; nothing here reads a database.

What is NOT sent, however the console shows it:
  - the caller's name, address and phone: not the fields, and not the chronology lines that carry them. The
    chronology is fail-safe: an event's free text is sent only for the kinds in EVENT_TEXT_KINDS (an explicit
    allow-list); every other kind (system, feed, radio, prealert, one not known yet) goes as kind + time + operator
    name with an empty text. An "Edited ..." line that touches a caller field is dropped whole, as is any other line
    that names one;
  - the operators' sign-in emails (a name only), every radio ID, rig and talker beyond a row's own alias, and the
    console's draw hints.
What IS sent as written, because the people on the call read it (every one of these can contain a name, address or phone
number that a human or a transcript put there; the server does NOT filter them): an incident's `remarks`, `type_note`,
`place` and address; the dispatches' text; the operators' notes and the dispatch remarks in the chronology; `status`
events (a unit's radio transcript, "E60 on scene: <said>"); `tones` events (paging-feed lines of up to 2000 characters
from outside the CAD); an alarm's `text`, `what`, `who` and `subject`; the radio rows' `text` in a detail (transcripts);
a premise note's `text`; a pre-plan point's `note`. The CAD does not write the caller's details into these fields
itself, but a human or a transcript can. Every free text goes through scrub(): an operator's sign-in email never
leaves ("<casey@example.org>" is dropped; any other token holding an address becomes "an operator"), and nothing else is
taken out: "ceiling height <6 ft", "½ mile" and a mayday's own words arrive as written, because a responder acts on
them (#737).
A talker's radio ID is never sent, by what it IS, not by how a number looks (many of our units' names are four digits):
an alarm's `who` and a radio row's `unit` lose the row's own `radio_id` (own_id); the `alarm` chronology lines, which
the CAD words and which carry no ID beside them, lose "radio 41228" and any bare 4+ digit number that is no unit on
the board (alarm_line). A number SAID on the air is no talker's ID: transcripts, notes, addresses and remarks are
never masked. Not scrubbed at all: unit names, pre-plan `label`, `geo_label`, `town`. scrub() reads at most
SCRUB_MAX_CHARS characters of a text (the rest is cut and the output ends with an ellipsis) and reads the compatibility
forms of "@", "<" and ">" as those, with format characters (zero width, direction marks) dropped. Residual: an email
written to defeat a pattern ("a%40x.org", "a&#64;x.org", "a (at) x.org").
Ids are strings (docs/mobile-api.md section 3.2), times unix seconds."""
from __future__ import annotations

import re
import unicodedata

from sizeup import sourcekeys

from .rev import rev_of

EVENT_MAX, DISPATCH_MAX, RADIO_MAX = 300, 50, 100        # a detail's lists are bounded (the CAD keeps 300 events)
SCRUB_MAX_CHARS = 20000       # the longest text scrub() reads: the rest is cut and the output ends with ELLIPSIS
ELLIPSIS = "\u2026"
_TOKEN = re.compile(r"\S+")
# "<casey@example.org>", or one cut off ("Casey <a@x"): the sign-in email the CAD writes after a name, and the space before
# it. No white space inside, so a "<" that means "less than" never takes the words after it. Linear: a run ends at the
# next "<", ">" or space.
_EMAIL_PART = re.compile(r" ?<[^\s<>]*@[^\s<>]*>?")
_AT_WORD = re.compile(r"@[^\W\d_]+[,.;:!?)]*")          # "@Sample": a place's or a person's word, no address
# The other forms of the three characters the patterns look for: full width and small.
_FORMS = str.maketrans({"\uff20": "@", "\ufe6b": "@", "\uff1c": "<", "\ufe64": "<", "\uff1e": ">", "\ufe65": ">"})
# An `alarm` line up to who was talking ("DRILL — EMERGENCY: radio 41228 mayday on FG1 ..."): only there can an ID be.
_LINE_HEAD = "EMERGENCY: "
_LINE_ID = re.compile(r"radio \d{3,}(?:, ?\d{3,})*(?!\w)|\d{4,}(?!\w|\.\d)", re.I)      # as alarms.who words it
_LINE_WHO = re.compile(r"\S*(?: \([^()]{1,60}\))?")
_LINE_BESIDE = re.compile(r" \(\d{4,}\)")
UNIDENTIFIED = "an unidentified radio"


def _token(m: re.Match) -> str:
    t = m.group(0)
    # (a standalone " @ " is a place's: "40 Example Rd @ Sample Market")
    return "an operator" if "@" in t and t != "@" and not _AT_WORD.fullmatch(t) else t


def scrub(text) -> str:
    """A free text with no operator sign-in email in it (the CAD writes "Name <email>", or the bare email of a person
    with no name, into event lines and alarm words), and everything else as written. The text is read up to
    SCRUB_MAX_CHARS characters (the rest is cut and the output ends with an ellipsis, so a reader can tell); format
    characters (zero width, direction marks) are dropped; a "<...>" part goes only when it is an address; every other
    whitespace-delimited token holding an address, in any form, becomes "an operator" (a standalone "@" and an "@Sample"
    stay). Every step is one linear pass."""
    s = str(text or "")
    cut = len(s) > SCRUB_MAX_CHARS
    s = "".join(c for c in s[:SCRUB_MAX_CHARS].translate(_FORMS) if unicodedata.category(c) != "Cf")
    out = _TOKEN.sub(_token, _EMAIL_PART.sub("", s))
    return out + ELLIPSIS if cut else out


def _ids(radio_id) -> list[str]:
    """A row's radio ID(s) ("41228", "41228, 41229"), the longest first."""
    return sorted({x.strip() for x in str(radio_id or "").split(",")} - {""}, key=len, reverse=True)


def _mask(s: str, ids: list[str]) -> str:
    """s without these radio IDs, however an alias wears one: "41228", "radio 41228", "ID41228", "RID_41228"."""
    for rid in ids:
        one = re.escape(rid)
        s = re.sub(rf"(?<=\S) \({one}\)", "", s)                  # "E64 (41228)": the unit says it
        s = re.sub(rf"(?<![A-Za-z0-9])(?:(?:radio|rid|id)[ _.:#-]*)?{one}(?![A-Za-z0-9])", UNIDENTIFIED, s, flags=re.I)
    return re.sub(rf"{UNIDENTIFIED}(?:, ?{UNIDENTIFIED})+", UNIDENTIFIED, s)


def own_id(label, radio_id) -> str:
    """Who is talking, as the row names them, without the row's own radio ID(s) (`radio_id`): "radio 41228" and a bare
    "41228" become "an unidentified radio", "E64 (41228)" becomes "E64". A unit whose name is a number keeps it: only
    the row's own ID is one."""
    return _mask(scrub(label), _ids(radio_id))


def alarm_line(text, units=frozenset(), radio_ids=()) -> str:
    """An `alarm` chronology line, whose words are the CAD's own (alarms.line: "EMERGENCY: <who> <what> on FG1 at
    14:32:10"). Only <who> can be a radio ID: one of the call's alarms' (`radio_ids`) goes; so does "radio 41228", and a
    bare number of 4 or more digits unless it is a unit's name (`units`, the board's). The rest arrives as written
    ("squawk 7700", "raised 1500 min late")."""
    s = scrub(text)
    head, sep, rest = s.partition(_LINE_HEAD)
    if not sep:
        return s
    ids = sorted({i for r in radio_ids for i in _ids(r)}, key=len, reverse=True)
    m = _LINE_ID.match(rest)
    if m is not None:
        keep = m.group(0) in units and m.group(0) not in ids
        return s if keep else head + sep + UNIDENTIFIED + rest[m.end():]
    # an alias that is an ID or wears one ("77A4", "ID41228"), or a rig with one beside it ("E64 (41228)")
    said = _LINE_WHO.match(rest).group(0)
    who = _LINE_BESIDE.sub(f" ({UNIDENTIFIED})", _mask(said, ids))
    return head + sep + who + rest[len(said):]


def name_of(operator) -> str:
    """An operator as the people see them: the name, never the sign-in email (see scrub: nothing with an "@" is left).
    A bare email is no name: "" ."""
    s = scrub(operator).strip()
    return "" if s == "an operator" else s


def sid(v) -> str | None:
    return None if v is None else str(v)


def with_rev(obj: dict) -> dict:
    """obj plus its `rev` (the hash of everything else in it)."""
    return {**obj, "rev": rev_of(obj)}


# the lists' codes an incident (or an earlier call) carries, each with the list that names it
NAMED = {"type": "event_types", "subtype": "event_subtypes", "disposition": "dispositions",
         "received_via": "received_via"}


def _names(row: dict, lists, *fields: str) -> dict:
    """{<field>_name} for those of these codes that have a name now (Settings > Lists): no key for the others. lists:
    the CAD's lists as they are now; None: no names."""
    if lists is None:
        return {}
    return {f"{f}_name": n for f in fields if (n := lists.name_if_any(NAMED[f], row.get(f)))}


def _status(lists, code: str, unit: str) -> dict:
    """{status_name, status_role} of a unit's status, as the console words it for that unit; nothing for a code the
    lists don't have. status_role "": a status with no role."""
    if lists is None or not code:
        return {}
    name = lists.label(code, unit)
    if name == code and not lists.name_if_any("unit_statuses", code):
        return {}
    return {"status_name": name, "status_role": lists.role(code)}


def _assignment(a: dict, lists=None) -> dict:
    return {"unit_id": sid(a.get("unit_id")), "name": a.get("name") or "", "status": a.get("status") or "",
            **_status(lists, a.get("status") or "", a.get("name") or ""),
            "dispatched_at": a.get("dispatched_at"), "enroute_at": a.get("enroute_at"),
            "onscene_at": a.get("onscene_at"), "cleared_at": a.get("cleared_at"), **_assumed(a), **_unconfirmed(a)}


def _assumed(row: dict) -> dict:
    """`assumed: true` as the store says it (store.assumed(), the console's rule), else no key at all."""
    return {"assumed": True} if row.get("assumed") else {}


def _unconfirmed(row: dict) -> dict:
    """`unconfirmed: true` for a status worked out and not said (#1672), or a mayday only one speech model heard
    (#1664), as the row says it, else no key at all."""
    return {"unconfirmed": True} if row.get("unconfirmed") else {}


def _notices(i: dict) -> dict:
    """notice_info (on a notice) and place_notices (at its building), as sizeup/cad/notices.py put them; else no key."""
    out = {}
    if i.get("notice") and (n := i.get("notice_info")):
        out["notice_info"] = {k: n[k] for k in ("what", "title", "until_at", "open_ended")}
    if i.get("place_notices"):
        out["place_notices"] = [{**{k: n[k] for k in ("title", "until_at", "open_ended", "why", "place") if k in n},
                                 "incident_id": sid(n["incident_id"])} for n in i["place_notices"]]
    if i.get("route_notices"):
        out["route_notices"] = [{**{k: n[k] for k in ("title", "until_at", "open_ended", "place", "units") if k in n},
                                 "incident_id": sid(n["incident_id"])} for n in i["route_notices"]]
    return out


def incident_summary(i: dict, lists=None) -> dict:
    """What a list or the snapshot shows of an incident (no rev yet). notice (#1349): the store's, left out when false.
    lists: the CAD's, for the names beside the codes."""
    return {**_names(i, lists, *NAMED),
            **({"notice": True} if i.get("notice") else {}),
            **({"acknowledged": i["acknowledged"]} if i.get("notice") and i.get("acknowledged") else {}),
            **_notices(i), "id": sid(i["id"]), "number": i.get("number"), "status": i.get("status") or "", "type": i.get("type") or "",
            "subtype": i.get("subtype") or "", "emergency": bool(i.get("emergency")),
            "received_via": i.get("received_via") or "", "priority": i.get("priority"),
            "address": scrub(i.get("address")), "unit": scrub(i.get("unit")), "cross_street": scrub(i.get("cross_street")),
            "place": scrub(i.get("place")), "lat": i.get("lat"), "lon": i.get("lon"),
            "remarks": scrub(i.get("remarks")), "disposition": scrub(i.get("disposition")),
            "source": i.get("source") or "", "created_at": i.get("created_at"), "accepted_at": i.get("accepted_at"),
            "closed_at": i.get("closed_at"), "until_at": i.get("until_at"),
            # moves with the chronology (a note adds an event): the change log hashes this summary, which shows
            # nothing of the events themselves. The largest id, not a count: the detail carries only the last 300 events.
            "last_event_id": max((e["id"] for e in i.get("events") or [] if e.get("id") is not None), default=None),
            "units": [_assignment(a, lists) for a in i.get("assignments") or []]}


def detail_facts(full: dict) -> dict:
    """The fields the detail adds from the call's own row."""
    return {"type_note": scrub(full.get("type_note")), "place_address": scrub(full.get("place_address")),
            "geo_label": full.get("geo_label") or "", "town": full.get("town") or "",
            "aircraft": ({"type": full.get("acft_type") or "", "nature": full.get("acft_nature") or "",
                          "eta_min": full.get("acft_eta"), "runway": full.get("acft_runway") or "",
                          "souls": full.get("acft_souls"), "level": full.get("acft_level"),
                          "fuel": full.get("acft_fuel") or "", "cargo": full.get("acft_cargo") or ""}
                         if full.get("acft_type") else None)}


PAGES_MAX = 50


def call_pages(pages: list[dict]) -> list[dict]:
    """A call's 60 Control pages as the app gets them (Sources.call_pages): the words scrubbed as a radio row's are; over
    the spec's most, the one that made the call and the newest."""
    if len(pages) > PAGES_MAX:
        keep = [p for p in pages if p["opened"]]
        pages = sorted(keep + [p for p in pages if not p["opened"]][-(PAGES_MAX - len(keep)):], key=lambda p: p["at"])
    return [{**p, "text": scrub(p["text"]), "incident_id": sid(p["incident_id"])} for p in pages]


def incident_revs(i: dict, radio: str, pages: list | None = None, lists=None) -> tuple[dict, str, str]:
    """(an item of the lists and the snapshot with its rev, the rev of everything but the radio rows, the rows' own).
    i: store.incidents_lean(); radio: the hash of the call's radio rows as the detail returns them. The item's rev
    covers what GET /incidents/{id} returns of the call (not the premise and pre-plan notes), by the detail's own
    functions, so it moves when the detail does and not otherwise. Those parts are hashed, not sent. pages: the call's
    (call_pages): nesting, Separate and Merge change them without touching the call's own row."""
    out = incident_summary(i, lists)
    rest = rev_of({**out, **detail_facts(i), "_dispatches": [_dispatch(d) for d in (i.get("dispatches") or [])[-DISPATCH_MAX:]],
                   **({"_pages": call_pages(pages)} if pages else {})})
    return {**out, "rev": rev_of([rest, radio])}, rest, radio


# Event kinds (store._event) whose text is the CAD's own wording or an operator's note: sent. Not listed, so never sent
# as text: "system" (its "Caller info: name · address · phone" line), "radio" (a row's words, possibly another P25
# system's), "feed" (a page or a feed's text, up to 2000 characters), "prealert", and any kind added later.
EVENT_TEXT_KINDS = frozenset({"created", "accepted", "dismissed", "note", "upgrade", "dispatch", "remarks", "tones",
                              "attach", "status", "closed", "reopened", "alarm", "auto"})
_CALLER = re.compile(r"caller|phone", re.I)       # "caller: ", "caller address: ", "phone: " (store.update's labels)


def event_text(kind: str, text: str, units=frozenset(), radio_ids=()) -> str:
    """The chronology line as the app may read it (see the module docstring). units: the board's unit names;
    radio_ids: the call's alarms' (alarm_line)."""
    text = _event_text(kind, text)
    return alarm_line(text, units, radio_ids) if kind == "alarm" else scrub(text)


def _event_text(kind: str, text: str) -> str:
    if kind == "edit":
        # store.update joins "label: value" with "; ", and a value may hold "; " itself: so a line that touches a caller
        # field is dropped whole, never split
        return "Edited caller details" if _CALLER.search(text) else text
    return text if kind in EVENT_TEXT_KINDS and not text.startswith("Caller info:") else ""


def _event(e: dict, units=frozenset(), radio_ids=()) -> dict:
    return {"id": sid(e.get("id")), "at": e.get("at"), "kind": e.get("kind") or "",
            "text": event_text(e.get("kind") or "", e.get("text") or "", units, radio_ids),
            "operator": name_of(e.get("operator")), "unit_id": sid(e.get("unit_id"))}


def _dispatch(d: dict) -> dict:
    return {"id": sid(d.get("id")), "at": d.get("at"), "kind": d.get("kind") or "", "text": scrub(d.get("text")),
            "operator": name_of(d.get("operator")), "unit_ids": [sid(u) for u in d.get("unit_ids") or []]}


def _at_address(row: dict) -> dict:
    """The other address of this building an item is filed under (sizeup/cad/atbuilding.py); no key for this one's."""
    if not row.get("at_address"):
        return {}
    return {"at_address": scrub(row["at_address"])}


def _priority(row: dict):
    """As recorded; another address's is sent as 2, since an installed app takes 1 as critical and puts the first hazard
    on the lock screen. Site information, where it is edited, keeps the recorded one."""
    return 2 if row.get("at_address") else row.get("priority")


def _premise(n: dict) -> dict:
    return {"id": sid(n.get("id")), "category": n.get("category") or "", "priority": _priority(n),
            "text": scrub(n.get("text")), "label": scrub(n.get("label")), "review_due": bool(n.get("review_due")),
            "expires_at": n.get("expires_at"), "updated_at": n.get("updated_at"), "nearby": bool(n.get("nearby")),
            **_at_address(n)}


def _preplan(p: dict) -> dict:
    return {"id": sid(p.get("id")), "kind": p.get("kind") or "", "label": p.get("label") or "",
            "note": scrub(p.get("note")), "lat": p.get("lat"), "lon": p.get("lon"), "level": p.get("level"),
            "priority": _priority(p), "review_due": bool(p.get("review_due")), "nearby": bool(p.get("nearby")),
            **_at_address(p)}


def radio_row(r: dict) -> dict:
    """A radio-log row on a call: its words and channel, and who said them: the talker's alias, else the rig the radio is
    on (comms.for_incidents: `talker`, `rig`); never the radio ID."""
    talker, rig = (r.get("talker") or "").strip(), (r.get("rig") or "").strip()
    who = rig if rig and talker in ("", (r.get("radio_id") or "").strip()) else talker
    return {"id": str(r.get("id")), "at": r.get("start"), "channel": r.get("channel") or "",
            "text": scrub(r.get("text")), "unit": own_id(who, r.get("radio_id")),
            "emergency": bool(r.get("emergency")),
            "has_audio": bool(r.get("has_audio")), "duration_s": r.get("duration_s") or 0.0,
            "channel_key": r.get("channel_key"), "voice_at_s": r.get("voice_at_s")}


def radio_rows(rows: list[dict], sees_context: bool) -> list[dict]:
    """The call's radio rows the reader may see (sourcekeys.may_see_context: another P25 system's rows only for a
    signed-in person, the console's one gate), newest first, at most RADIO_MAX."""
    keep = [r for r in rows if sees_context or not sourcekeys.is_context(r)]
    return [radio_row(r) for r in keep[:RADIO_MAX]]


def incident_detail(full: dict, premise: list, preplan: list, radio: list, units=frozenset(),
                    radio_ids=(), pages=None, lists=None) -> dict:
    """One incident with its chronology, dispatches and what the person's role may see on its building (no rev yet).
    units: the board's unit names; radio_ids: the call's alarms' (alarm_line)."""
    out = incident_summary(full, lists)
    out.update(detail_facts(full))
    out.update({
        "events": [_event(e, units, radio_ids) for e in (full.get("events") or [])[-EVENT_MAX:]],
        "dispatches": [_dispatch(d) for d in (full.get("dispatches") or [])[-DISPATCH_MAX:]],
        "premise": [_premise(n) for n in premise], "preplan": [_preplan(p) for p in preplan], "radio": radio,
        **({} if pages is None else {"pages": call_pages(pages)})})           # (None: the hub could not say)
    return out


def hydrant_facts(h: dict) -> dict:
    """What a hydrant is, on a call and on the map (#1709). tested_class and assumed_class apart: an assumed one can't
    be shown as tested by mistake."""
    return {"id": str(h["key"]), "number": h.get("number") or "", "status": h.get("status") or "",
            "tested_class": h.get("cls") or None, "assumed_class": h.get("cls_assumed") or None,
            "flow_gpm": h.get("gpm"), "lat": h["lat"], "lon": h["lon"]}


def _hydrant(h: dict) -> dict:
    return {**hydrant_facts(h), "lay": h.get("lay"), "straight_ft": h["straight_ft"]}


def _past_call(r: dict, lists=None) -> dict:
    """An earlier call at the building: what it was and how it ended, never who called, what was said or the address."""
    return {"incident_id": sid(r["id"]), "number": r.get("number"), "created_at": r.get("created_at"),
            "type": r.get("type") or "", "subtype": r.get("subtype") or "", "disposition": scrub(r.get("disposition")),
            "status": r.get("status") or "", "units": list(r.get("units") or []),
            **_names(r, lists, "type", "subtype", "disposition")}


BUILDING = ("at_point", "height_ft", "height_as_of", "year_built", "living_area_sqft", "style", "use_code", "heat", "fuel",
            "record_as_of")


def site_document(d: dict, page_images: bool, placed: bool = False) -> dict:
    """A site document of the console's list (preplan_docs.for_incident). Its title and floor as typed; never who
    uploaded or aligned it, its building's keys or its corners. placed (`site_info`): where someone put it on the map, the way
    it faces and its note."""
    pdf = d.get("mime") == "application/pdf"
    return {"id": sid(d["id"]), "kind": d.get("kind") or "other", "title": d.get("title") or "", "floor": d.get("floor"),
            "content_type": d.get("mime") or "", "bytes": d.get("bytes") or 0, "pages": d.get("pages") or 1,
            "page_images": page_images, "plan_page": d.get("page") if pdf else None,
            "admin_only": bool(d.get("admin_only")), "nearby": bool(d.get("nearby")), "updated_at": d.get("updated_at"),
            **({"lat": d.get("at_lat"), "lon": d.get("at_lon"), "heading": d.get("heading"), "note": d.get("note") or ""}
               if placed else {}), **_at_address(d)}


def _own_building(building: dict) -> dict:
    """The department's own name, floors and notes (sizeup/cad/ownbuildings.py facts()), each left out when empty."""
    return {k: v if k == "floors" else scrub(v) for k in ("name", "floors", "notes")
            if (v := building.get(k)) not in (None, "")}


def _around(parts: dict, lists=None) -> dict:
    """sizeup/cad/surroundings.py's three parts, for a call and for a place looked up. A part is null when it is not known,
    or could not be read (the caller's `failed`): never an empty one."""
    water, building, past = parts["hydrants"], parts["building"], parts["history"]
    return {"hydrants": water and {k: [_hydrant(h) for h in water[k]] for k in ("near", "out_of_service")},
            "building": building and {**{k: building[k] for k in BUILDING}, **_own_building(building)},
            "history": past and {
                "total": past["total"], "recent": [_past_call(r, lists) for r in past["recent"]],
                "past_year": {"total": past["year"]["n"], "false_alarms": past["false_alarms"]["n"],
                              "by_type": [{"type": t["type"], "total": t["n"], **_names(t, lists, "type")}
                                          for t in past["year"]["by_type"]]}}}


def size_up(inc: dict, parts: dict, failed: list[str], lists=None) -> dict:
    """What is around a call (no rev yet)."""
    documents = {"documents": parts["documents"]} if "documents" in parts else {}     # absent: the feature is off
    outlines = {"outline_ids": parts["outline_ids"]} if "outline_ids" in parts else {}
    return {"incident_id": sid(inc["id"]), **_around(parts, lists), **documents, **outlines, "failed": failed}


def place(p: dict, pid: str) -> dict:
    """A search result (sizeup/cad/lookup.py)."""
    return {"id": pid, **{k: p[k] for k in ("kind", "label", "detail", "town", "lat", "lon", "approximate")}}


def place_size_up(found: dict, premise: list | None, preplan: list | None, parts: dict, failed: list[str],
                  more: dict, lists=None) -> dict:
    """A place's notes, points and surroundings (no rev yet). premise / preplan: null when they could not be read."""
    return {"place": found, "premise": None if premise is None else [_premise(n) for n in premise],
            "preplan": None if preplan is None else [_preplan(p) for p in preplan], **_around(parts, lists), **more,
            "failed": failed}


# what a status's role (Settings > Lists) means to the app; no role, or a code the lists don't have: "other"
UNIT_STATES = {"free": "available", "dispatched": "dispatched", "enroute": "responding", "onscene": "on_scene",
               "oos": "out_of_service"}


def unit(u: dict, lists) -> dict:
    """A unit (no rev yet). `notes` and the console's status sets stay out. lists: the CAD's lists as they are now
    (what the status means, and its name)."""
    ids = u.get("incident_ids") or ([u["incident_id"]] if u.get("incident_id") else [])
    return {"id": sid(u["id"]), "name": u.get("name") or "", "kind": u.get("kind") or "",
            "title": u.get("title") or "", "station": u.get("station") or "", "department": u.get("department") or "",
            "board": u.get("board") or "", "response": u.get("response") or "", "status": u.get("status") or "",
            "status_at": u.get("status_at"), "out_of_service": u.get("out_of_service") or "",
            "spare": bool(u.get("spare")), "mutual_aid": bool(u.get("mutual_aid")),
            "incident_ids": [str(i) for i in ids], "incident_number": u.get("incident_number"), **_assumed(u),
            "state": UNIT_STATES.get(lists.role(u.get("status") or ""), "other"),
            "status_name": lists.label(u.get("status") or "", u.get("name") or "", u.get("board")),
            **({"status_role": lists.role(u["status"])} if lists.name_if_any("unit_statuses", u.get("status")) else {})}


# clear_by on a mayday the hub ended itself: a new transcript took the word from it (#1664; alarms.WORD_GONE).
ENDED_BY_HUB = "new transcript: no mayday"


def alarm(a: dict, state: str) -> dict:
    """An emergency alarm or notice (no rev yet). `who` is the label the console shows (never a separate radio ID).
    state: open | notice | recent."""
    return {"id": sid(a["id"]), "state": state, "level": a.get("level") or "", "at": a.get("at"),
            "created_at": a.get("created_at"), "what": own_id(a.get("what"), a.get("radio_id")),
            "who": own_id(a.get("who"), a.get("radio_id")),
            "channel": a.get("channel") or "", "text": scrub(a.get("text")),
            "emergency": bool(a.get("emergency")),
            "drill": bool(a.get("drill")), "source": a.get("source") or "", "subject": scrub(a.get("subject")),
            "incident_id": sid(a.get("incident_id")), "incident_number": a.get("incident_number"),
            "has_clip": bool(a.get("has_clip")), "quiet": bool(a.get("quiet")),
            "ack_by": name_of(a.get("ack_by")), "ack_at": a.get("ack_at"),
            "clear_by": name_of(a.get("clear_by")), "clear_at": a.get("clear_at"),
            **({"ended_at": a["ended_at"]} if a.get("ended_at") else {}),
            # (an all clear a person gave settles it: only the hub's own ending keeps the mark)
            **(_unconfirmed(a) if not a.get("clear_at") or a.get("clear_by") == ENDED_BY_HUB else {})}
