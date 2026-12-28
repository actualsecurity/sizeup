"""The CAD's vocabulary, from one data file: data/cad_lists.json.

Everything the console offers as a list lives there, in the order the department's sheet
("[TEMPLATE] PCFD ECC OPS") has it. Each item has the sheet's code (what is stored, matched and
exported to CSV, so the exports line up with the old sheet) and a readable name (what the console
shows). A new export can replace the file without a code change:

    event_types                      {code, name, color}: Type dropdown and the colored type cells
    event_subtypes                   {code, name}: Subtype dropdown
    type_subtypes                    TYPE -> allowed subtypes (listed with none, or missing: no subtype).
                                     type_subtypes_partial: which types PCFD gave, which are to confirm
    dispositions                     {code, name}: Close event needs one
    received_via                     {code, name}: how the call came in
    event_class                      emergency / non-emergency by TYPE/SUBTYPE, */SUBTYPE or TYPE
    event_notice                     notice / call by the same keys: shown apart from the calls (#1349)
    unit_statuses                    {code, name, role, bg, fg}: the status dropdown; the role is what
                                     the store does with it (free, oos, dispatched, enroute, onscene);
                                     free_status: the free one Close event sets (else the first free);
                                     release_on_close: the free ones that say how a unit left a call
                                     (Cancelled, Cancelled enroute ...): Close event sets them back too (#232)
    agency_status_sets               the statuses other agencies' units go through (#219): set id ->
                                     {statuses (the first: what one goes on a call as), labels (a status
                                     named otherwise for that set), flow (its own next-step buttons), title,
                                     third_party}; boards: board id -> set, default; a unit's own
                                     (units.<code>.status_set) first; third_party_only: the statuses only a
                                     third_party set's units may be put in (DO, Dispatch other)
    event_statuses                   name + colors per event status
    unit_kinds, unit_boards, units   the status boards (null = a blank separator row; group_by kind,
                                     rest_title, folded: how the board shows them) and per-unit kind /
                                     spoken name / title / spare / department. Unit codes are the
                                     department's, kept as written (242_eNG, 239_Cascd: any case)
    unit_placeholders                a regex for the codes that are a department's placeholder, not a unit (a
                                     county CAD's "department dispatched, no unit yet" entry; placeholder()):
                                     assigned first, released when a unit of its department signs on
                                     (store.py), never located, never apparatus in matching (sources.py)
    joint_response                   town -> the units of a department answering jointly with PCFD
                                     (Rye Brook): direct units, picked by kind after PCFD's own, first
                                     on an event in that town
    spoken                           TYPE, TYPE/SUBTYPE or */SUBTYPE -> as the dispatch voice says it
    dispatch_wording                 the dispatch as templates (new / add-on / upgrade, full response,
                                     remarks, lead-in: "Port Chester and Rye Brook Fire" when theirs go)
    dispatch_tones                   joint town -> its alert tones (null: not known, PCFD's are played)
    run_cards                        the default cards seeded once into the database (remarks: a line for
                                     the dispatcher, shown with the recommendation, #87; confirmed: the
                                     department's own policy, not a stand-in, #105). A slot is
                                     {"kind": "engine", "count": 3} ("ladder|tower": either; "any": any
                                     apparatus, ANY_KIND), {"unit": "2398"} or {"all": "Port Chester FD"}
                                     (the full department: sizeup/cad/runcards.py)
    geo_town_order, geo_town_aliases Location suggestions: which towns come first
    location_qualifiers              {code, name, short, spoken}: where at a location ("In front of": the console's pick
                                     list, "IFO": the text, "in front of": the dispatch voice and a page as heard).
                                     Stored by code on an event (incidents.location_qualifier) and a hydrant: shown in
                                     front of the address ("IFO 12 Sample St"), never a point moved. Not in the file:
                                     DEFAULT_QUALIFIERS
    notification_kinds               {code, name}: what a Notification is about, shown after its type ("Notification /
                                     Fire · Hydrants OOS"): set by the admins' rules or by hand (sizeup/cad/notif.py).
                                     HYD-OOS and HYD-IS are what the hydrant rules set. Not in the file: DEFAULT_NOTIF_KINDS

Any item may carry "confirm": why its meaning or role is a guess. Settings shows it as "meaning to
confirm" until someone edits or confirms the item there (the override drops the note), as it does for a
unit with no name (no spoken name, no title: shown as its code).

load() checks it and raises ListsError (with the file and the reason) on anything inconsistent.
The file is the defaults: the Settings page's edits are kept in the CAD database and laid over it
(sizeup/cad/settings.py) before build() checks the result the same way. An item can be retired
("retired": true): still named on old events, off the pick lists (codes() is the active ones).

Units answer one of three ways (units.<code>.response, else from the flags): "fire" (PCFD's and the
joint-response department's apparatus: run cards by kind, "tick all", the dispatch), "mutual_aid"
(another department's: only when named or picked by hand) and "agency" (EMS, PD, utilities: the
unit_kinds marked attach_only; never on a run card, never dispatched or said on the air, only
attached to an event when they show up). Attached, one starts Dispatched (assigned, not yet
responding) and goes through its agency_status_sets set like our rigs (#219): Port Chester EMS the whole
run of them, the other agencies the same but Out of service. Third-party units (a third_party set:
keyholders, the Knox box, utilities, police, town departments) are requested by us and dispatched by
someone else: they go on a call Dispatched, never Responding, may be put in Dispatch other (DO, theirs
only), automation never moves them (it follows the fire response only), and a keyholder can be Notified
not responding / Failure to respond.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_PATH = ROOT / "data" / "cad_lists.json"
ROLES = ("free", "oos", "dispatched", "enroute", "onscene")
EVENT_STATUSES = ("queued", "pending", "open", "active", "closed", "dismissed")   # open: a notice with no units (a label)
CLASSES = ("emergency", "non-emergency")
# A notice kind's two choices (Settings > Lists, key "kind:CODE" for a notification sub-type, else TYPE[/SUBTYPE]):
# whether one with no end time stays up until closed, and what it is about (sizeup/cad/notices.py). "street" is on no
# other call, as "department" (#1437 gives it more).
NOTICE_ABOUT = ("building", "street", "department")
NOTICE_CHOICE = {"stays": False, "about": "building"}      # a new kind
NOTICE_DEFAULTS = {"kind:ALARM-OFF": {"stays": True}, "kind:ALARM-TEST": {"stays": True}, "kind:SPRINKLER": {"stays": True},
                   "kind:ROAD": {"about": "street"}, "kind:WATER-MAIN": {"about": "street"},
                   "kind:UTILITY": {"about": "street"}, "kind:COVERAGE": {"about": "department"}}
# (the built-in ones: a list saved before has them too)
NOTICE_CLASSES = ("notice", "call")          # event_notice: shown apart as a Notice, or among the calls (#1349)
CODE = re.compile(r"[A-Z0-9][A-Z0-9_\-]{0,23}")                  # types, subtypes, new unit codes
UNIT_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,23}")        # unit codes as the department wrote them
LONG_CODE = re.compile(r"[A-Z0-9][A-Z0-9 _/\-]{0,39}")           # dispositions, statuses, received via
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
RESPONSES = ("fire", "mutual_aid", "agency")
HOME_DEPARTMENT = "Port Chester FD"     # whose apparatus a run card's full-department slot ({"all": ...}) calls
ANY_KIND = "any"                        # a run-card kind slot that takes any apparatus ("1 × any")
ANY_SKIPS = ("chief",)                  # ...but not a chief officer's car (those are named on a card)
COMMAND = "IC"                          # Incident command: one unit per event
LIST_SECTIONS = ("event_types", "event_subtypes", "dispositions", "received_via", "unit_statuses", "location_qualifiers",
                 "notification_kinds")
# Where at a location (Settings > Lists > Location qualifiers): a data file without its own list gets these.
DEFAULT_QUALIFIERS = (
    {"code": "IFO", "name": "In front of", "short": "IFO", "spoken": "in front of"},
    {"code": "ACROSS", "name": "Across from", "short": "ACROSS", "spoken": "across from"},
    {"code": "REAR", "name": "Rear of", "short": "REAR", "spoken": "rear of"},
    {"code": "CORNER", "name": "Corner of", "short": "COR", "spoken": "corner of"},
    {"code": "OPP", "name": "Opposite", "short": "OPP", "spoken": "opposite"},
    {"code": "NEAR", "name": "Near", "short": "NR", "spoken": "near"},
    {"code": "SIDE", "name": "Side of", "short": "SIDE", "spoken": "side of"},
    {"code": "BETWEEN", "name": "Between", "short": "BTWN", "spoken": "between"},
)
# What a Notification is about (Settings > Lists > Notification sub-types, sizeup/cad/notif.py): a data file without its
# own list gets these.
DEFAULT_NOTIF_KINDS = (
    {"code": "HYD-OOS", "name": "Hydrants OOS"},
    {"code": "HYD-IS", "name": "Hydrants back in service"},
    {"code": "ROAD", "name": "Road closure"},
    {"code": "WATER-MAIN", "name": "Water main"},
    {"code": "ALARM-OFF", "name": "Alarm offline"},
    {"code": "ALARM-TEST", "name": "Alarm on test"},
    {"code": "SPRINKLER", "name": "Sprinkler offline"},
    {"code": "UTILITY", "name": "Gas / utility work"},
    {"code": "TRAINING", "name": "Drill / training"},
    {"code": "COVERAGE", "name": "Coverage"},
    {"code": "OTHER", "name": "Other"},
)
QUAL_SHORT_MAX, QUAL_SPOKEN_MAX = 12, 40
QUAL_SHORT = re.compile(r"[A-Za-z0-9][A-Za-z0-9/&.\- ]{0,11}")      # "IFO", "R/O", "BTWN"
QUAL_SPOKEN = re.compile(r"[a-z][a-z' ]{0,39}")                      # "in front of": words only (said and heard)
# Dispositions only the hub sets (a passed Until: store.expire_until): named on events, never on a pick list, refused
# from a person's Close. Set here, so an edit in Settings can't make one pickable.
SYSTEM_DISPOSITIONS = ("EXPIRED",)


NOTIFICATION = "NOTIF"                    # the Notification type's code (Settings > Lists)


class ListsError(ValueError):
    """The data file is missing, not JSON, or inconsistent."""


def key(typ: str, subtype: str = "") -> str:
    """'ALARM', 'COMM' -> 'ALARM/COMM' (how run cards, colors and spoken phrases are keyed)."""
    return f"{typ}/{subtype}" if subtype else typ


def _squash(s) -> str:
    """'Co-Resd ' -> 'CORESD': letters and digits only, upper case (Lists.match_subtype)."""
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def _stems(w: str) -> set[str]:
    """A word and its simple singular: 'SPRINKLERS' -> {'SPRINKLERS', 'SPRINKLER'}; 'BOXES' -> also 'BOX'."""
    out = {w}
    if len(w) > 3 and w.endswith("S"):
        out.add(w[:-1])
        if w.endswith("ES"):
            out.add(w[:-2])
    return out


@dataclass
class Lists:
    event_types: tuple[dict, ...]            # {"code", "name", "color"}
    event_subtypes: tuple[dict, ...]         # {"code", "name"}
    type_subtypes: dict[str, tuple[str, ...]]
    dispositions: tuple[dict, ...]
    received_via: tuple[dict, ...]
    event_class: dict[str, str]              # "NOTIF" / "*/WATER" / "RESCUE/WATER" -> emergency | non-emergency
    unit_statuses: tuple[dict, ...]          # {"code", "name", "role", "bg", "fg"}
    event_statuses: dict[str, dict]          # status -> {"name", "bg", "fg"}
    unit_kinds: tuple[dict, ...]             # {"id", "label"}
    unit_boards: tuple[dict, ...]            # {"id", "title", "units": [code | None]}
    units: dict[str, dict]
    spoken: dict[str, str]
    run_cards: tuple[dict, ...]              # {"type": key, "slots": [...]}
    geo_town_order: tuple[str, ...]
    geo_town_aliases: dict[str, str]
    unit_event_cell: dict = field(default_factory=dict)
    wording: dict = field(default_factory=dict)            # dispatcher.WORDING keys -> template
    joint_response: dict = field(default_factory=dict)     # town -> {"tag", "units": (codes), "quick_add": (codes)}
    already_statuses: tuple[str, ...] = ()                 # add-on: units on the event in these are said
    full_response_kinds: tuple[str, ...] = ()              # "Tick all available PCFD apparatus"
    status_flow: dict = field(default_factory=dict)        # status | "*" -> (next statuses), the incident's unit buttons
    lead_in_joint_only: dict = field(default_factory=dict) # town -> the lead-in when only its units go
    free_status: str = ""                                  # the free status Close event sets ('' = the first free)
    release_on_close: tuple[str, ...] = ()                 # free statuses tied to the call they were set on (#232)
    type_subtypes_partial: dict = field(default_factory=dict)  # {"given": [types], "confirm": {type: why}}
    dispatch_tones: dict = field(default_factory=dict)     # joint town -> [(hz, s), ...] | None (not known yet)
    agency_status_sets: dict = field(default_factory=dict) # {"default", "sets": {id: {statuses, labels}}, "boards"}
    unit_placeholders: str = ""                            # regex: a department's placeholder code ('' = none)
    full_department: dict = field(default_factory=dict)    # department -> {"always", "spare_for_engines", "pairs"}
    location_qualifiers: tuple[dict, ...] = ()             # {"code", "name", "short", "spoken"}: where at a location
    notification_kinds: tuple[dict, ...] = ()              # {"code", "name"}: a Notification's sub-type (notif.py)
    notice_choices: dict = field(default_factory=dict)     # key -> {stays, about}, where not the default
    event_notice: dict = field(default_factory=dict)       # as event_class -> notice | call (#1349)
    path: str = ""
    _names: dict[str, dict[str, str]] = field(default_factory=dict, repr=False)
    _board_of: dict[str, str] = field(default_factory=dict, repr=False)
    _placeholder: re.Pattern | None = field(default=None, repr=False)

    def __post_init__(self):
        self._placeholder = re.compile(self.unit_placeholders, re.I) if self.unit_placeholders else None
        for k in LIST_SECTIONS:
            self._names[k] = {x["code"]: x["name"] for x in getattr(self, k)}
        self._board_of = {c: b["id"] for b in self.unit_boards for c in b["units"] if c}
        if not self.agency_status_sets:          # a data file without them: assigned, responding, on location, cleared
            self.agency_status_sets = {"default": "all", "boards": {}, "third_party_only": (), "sets": {"all": {"statuses": tuple(
                c for c in (self._first("dispatched"), self._first("enroute"), self._first("onscene"), self._first("free")) if c),
                "labels": {}, "flow": {}, "title": "Agency", "third_party": False}}}

    def _first(self, role: str) -> str:
        return next((s["code"] for s in self.unit_statuses if s.get("role") == role and not s.get("retired")), "")

    # -- codes and names ----------------------------------------------------------------------------

    def codes(self, which: str) -> tuple[str, ...]:
        """The active codes (what can be picked now); a retired one, or one only the hub sets (system), is still
        named (name())."""
        return tuple(x["code"] for x in getattr(self, which) if not x.get("retired") and not x.get("system"))

    def retired(self, which: str, code: str) -> bool:
        return any(x["code"] == code and x.get("retired") for x in getattr(self, which))

    def name(self, which: str, code: str) -> str:
        return self._names[which].get(code, code)

    def name_if_any(self, which: str, code: str) -> str:
        """The item's name (a retired one's too); '' for no code or one the list doesn't have."""
        return self._names[which].get(code or "", "")

    @property
    def type_codes(self) -> tuple[str, ...]:
        return self.codes("event_types")

    @property
    def subtype_codes(self) -> tuple[str, ...]:
        return self.codes("event_subtypes")

    @property
    def disposition_codes(self) -> tuple[str, ...]:
        return self.codes("dispositions")

    @property
    def received_codes(self) -> tuple[str, ...]:
        return self.codes("received_via")

    def type_label(self, typ: str, subtype: str = "") -> str:
        """As the console shows it: 'Service / Boat'."""
        if not typ:
            return f"? / {self.name('event_subtypes', subtype)}" if subtype else ""
        t = self.name("event_types", typ)
        return f"{t} / {self.name('event_subtypes', subtype)}" if subtype else t

    # -- location qualifiers ------------------------------------------------------------------------

    def qualifier(self, code: str) -> dict | None:
        """The item ({code, name, short, spoken}), a retired one too; None for none or a code not on the list."""
        return next((q for q in self.location_qualifiers if q["code"] == code), None) if code else None

    def qualifier_code(self, text: str, keep: str = "") -> str:
        """What was picked or typed -> its code: the code, the short form, the name or the spoken form, any case ('' for
        none). An active one, or keep (what the record has now: a retired one stays). ValueError otherwise."""
        t = " ".join(str(text or "").split()).lower()
        if not t:
            return ""
        for q in self.location_qualifiers:
            if t in (q["code"].lower(), q["short"].lower(), q["name"].lower(), q["spoken"]):
                if not q.get("retired") or q["code"] == keep:
                    return q["code"]
        if keep and t == keep.lower():
            return keep                                  # (a code the list no longer has: as the record says it)
        live = ", ".join(q["short"] for q in self.location_qualifiers if not q.get("retired"))
        raise ValueError(f"location qualifier: one of {live} (not {str(text)[:20]!r})")

    def qualified(self, code: str, text: str, form: str = "short") -> str:
        """'IFO', '12 Sample St' -> 'IFO 12 Sample St' (form: short | name | spoken); the text alone without one. A code
        the list no longer has is shown as it is."""
        q = self.qualifier(code)
        word = (q[form] if q else code) if code else ""
        return " ".join(x for x in (word, (text or "").strip()) if x)

    def split_qualifier(self, text: str) -> tuple[str, str]:
        """An address typed with a qualifier in front ("IFO 12 Sample St", "across from 40 Example Ave") -> (its code, the
        address); ('', text) without one (an active one only, by its name, spoken form, short form or code; never the
        whole text). A one-word form only before a house number or an "@" place: "Side Hill Rd", "Near Rd" and "Cor
        Jesu Dr" are streets."""
        t = (text or "").strip()
        forms = sorted({(f, q["code"]) for q in self.location_qualifiers if not q.get("retired")
                        for f in (q["name"], q["spoken"], q["short"], q["code"])}, key=lambda x: -len(x[0]))
        for f, code in forms:
            m = re.match(rf"{re.escape(f)}(?=[\s,:]|$)[\s,:]*", t, re.I)
            rest = t[m.end():].strip() if m else ""
            if rest and (" " in f.strip() or re.match(r"[\d@]", rest)):
                return code, rest
        return "", t

    def qualifier_phrases(self) -> dict[str, str]:
        """The active ones as said -> code ("across from" -> "ACROSS"): what a page's transcript is read for
        (sizeup/dispatch.py parse)."""
        return {q["spoken"]: q["code"] for q in self.location_qualifiers if not q.get("retired")}

    # -- types ------------------------------------------------------------------------------------

    def subtypes_for(self, typ: str) -> tuple[str, ...]:
        """The subtypes a type allows now: its list in type_subtypes, active ones only. A type listed
        with none, or not in the map at all, takes no subtype."""
        return tuple(s for s in self.type_subtypes.get(typ, ()) if s in self.subtype_codes)

    def match_subtype(self, typ: str, said: str) -> tuple[str, tuple[str, ...]]:
        """A feed's or a page's subtype word under one of our types -> (the subtype when exactly one of the type's own
        matches, every match). Matched against each allowed subtype's code and name, case, spaces and punctuation
        aside: the same first, else a simple plural ("SPRINKLERS"), else one the short form of the other, 4 letters
        and half its length at least ("SPRINK", "APPLIANCE"; never "COMMUNICATIONS" for COMM). Only the type's own subtypes: never another type's."""
        w = _squash(said)
        subs = self.subtypes_for(typ) if typ in self.type_codes else ()
        if not w or not subs:
            return "", ()
        keys = {s: {_squash(s), _squash(self.name("event_subtypes", s))} - {""} for s in subs}
        for same in (lambda a, b: a == b, lambda a, b: bool(_stems(a) & _stems(b)),
                     lambda a, b: (min(len(a), len(b)) >= 4 and 2 * min(len(a), len(b)) >= max(len(a), len(b))
                                   and (a.startswith(b) or b.startswith(a)))):
            hits = tuple(s for s in subs if any(same(w, k) for k in keys[s]))
            if hits:
                return (hits[0] if len(hits) == 1 else ""), hits
        return "", ()

    def subtypes_named(self, typ: str, text: str) -> tuple[str, ...]:
        """The subtypes of one of our types a page's words name ("... for a sprinkler" -> SPRINK under a type that
        allows it): each allowed subtype's name, or its code when that is a word of 4 letters or more, as whole words
        (a plural too). Never another type's. WATER beside another is dropped: "a water condition from a sprinkler" is
        the sprinkler call."""
        t = " " + " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()) + " "
        subs = self.subtypes_for(typ) if typ in self.type_codes else ()
        out = []
        for s in subs:
            forms = {" ".join(re.sub(r"[^a-z0-9]+", " ", self.name("event_subtypes", s).lower()).split())}
            if re.fullmatch(r"[A-Z]{4,}", s):
                forms.add(s.lower())
            if any(f and re.search(rf" {re.escape(f)}(?:e?s)? ", t) for f in forms):
                out.append(s)
        return tuple(s for s in out if s != "WATER" or len(out) == 1)

    def map_gaps(self) -> list[str]:
        """What the type -> subtype map is missing: an active type with no entry (it takes no subtype
        until it has one), a retired subtype still listed (no longer offered)."""
        out = [f"{t}: not in the map (no subtype)" for t in self.type_codes if t not in self.type_subtypes]
        out += [f"{t}: {s} is retired" for t, subs in self.type_subtypes.items() if t in self.type_codes
                for s in subs if self.retired("event_subtypes", s)]
        return out

    def check_type(self, typ: str, subtype: str = "", required: bool = True) -> None:
        """Raises ValueError with the reason for a type / subtype code that isn't on the lists."""
        if not typ:
            if required:
                raise ValueError("Pick a type")
            if subtype:
                raise ValueError("Pick a type first")
            return
        if typ not in self.type_codes:
            if self.retired("event_types", typ):
                raise ValueError(f"{typ} retired")
            raise ValueError(f"type: {typ!r} is not an event type")
        if subtype and subtype not in self.subtypes_for(typ):
            if self.retired("event_subtypes", subtype):
                raise ValueError(f"{subtype} retired")
            if subtype not in self._names["event_subtypes"]:
                raise ValueError(f"subtype: {subtype!r} is not an event subtype")
            ok = self.subtypes_for(typ)
            raise ValueError(f"{typ} can't be {subtype}: " + (f"{', '.join(ok)} or none" if ok else "takes no subtype"))

    def check_key(self, k: str) -> tuple[str, str]:
        """'ALARM/COMM' -> ('ALARM', 'COMM'), checked."""
        typ, _, sub = (k or "").partition("/")
        self.check_type(typ, sub)
        return typ, sub

    def phrase(self, typ: str, subtype: str = "", base: str = "") -> str:
        """As the dispatch voice says it: 'a commercial fire alarm'. TYPE/SUBTYPE, then */SUBTYPE, then
        TYPE; in a subtype's phrase {type} is the type's ('{type} with multiple injuries' -> 'a motor
        vehicle accident with multiple injuries'). base: the type's phrase from elsewhere (a run card)."""
        def generic(t: str) -> str:
            return ("an " if t[:1] in "aeiou" else "a ") + t
        sp = ((self.spoken.get(key(typ, subtype)) or self.spoken.get(f"*/{subtype}")) if subtype else None)
        if sp:
            return sp.replace("{type}", base or self.spoken.get(typ) or generic(self.type_label(typ).lower()))
        p = base or self.spoken.get(typ)
        if p:
            return p
        if not typ:
            return "a call for service"
        return generic(self.type_label(typ, subtype).replace(" / ", ", ").lower())

    def is_notification(self, typ: str) -> bool:
        """The Notification type (NOTIF) and so its every subtype (a drill moved under it): 60 Control automation never
        dispatches to one that is non-emergency (automode._notif_held); other non-emergency events keep the feed's units."""
        return typ == NOTIFICATION

    def is_emergency(self, typ: str, subtype: str = "") -> bool:
        """TYPE/SUBTYPE, then */SUBTYPE, then TYPE; not listed = emergency."""
        for k in ([key(typ, subtype), f"*/{subtype}"] if subtype else []) + [typ]:
            if k in self.event_class:
                return self.event_class[k] == "emergency"
        return True

    def notice_choice(self, key_: str) -> dict:
        return {**NOTICE_CHOICE, **NOTICE_DEFAULTS.get(key_, {}), **self.notice_choices.get(key_, {})}

    def event_choice(self, typ: str, subtype: str = "") -> dict:
        """A type's choices, by is_notice's precedence."""
        keys = ([key(typ, subtype), f"*/{subtype}"] if subtype else []) + [typ]
        return self.notice_choice(next((k for k in keys if k in self.notice_choices), typ))

    def is_notice(self, typ: str, subtype: str = "", emergency: bool = False) -> bool:
        """The three kinds of event, decided here: an emergency; a notice (True: nobody responds to it, shown apart from
        the calls, attach only, #1349); else a non-emergency call, which is dispatched and worked like any call (only its
        phone alerts are never critical and the full department rule is off). Ask Store.notice for an event: it also
        counts an emergency page on it. TYPE/SUBTYPE, then */SUBTYPE, then TYPE in
        event_notice; not listed = a call. Never an emergency event, whatever its type says, and never a type that is
        itself an emergency now (event_class): Settings shows the tick off for those, so a rule stored earlier waits,
        unused, until the type is non-emergency again. (is_notification is another thing:
        what automation puts units on.)"""
        if emergency or self.is_emergency(typ, subtype):
            return False
        for k in ([key(typ, subtype), f"*/{subtype}"] if subtype else []) + [typ]:
            if k in self.event_notice:
                return self.event_notice[k] == "notice"
        return False

    # -- unit statuses ----------------------------------------------------------------------------

    @property
    def status_ids(self) -> tuple[str, ...]:
        return self.codes("unit_statuses")

    def role(self, status: str) -> str:
        """'' for a status that keeps the unit committed (acknowledged, dispatch other...)."""
        return next((s.get("role", "") for s in self.unit_statuses if s["code"] == status), "")

    def status_for(self, role: str) -> str:
        """The first status with that role: 'dispatched' -> 'DP'; 'free' -> free_status ('AV') when it is
        an active free status, else the first free one."""
        if role == "free" and self.free_status and self.free_status in self.free:
            return self.free_status
        return next(s["code"] for s in self.unit_statuses if s.get("role") == role and not s.get("retired"))

    @property
    def free(self) -> tuple[str, ...]:
        return tuple(s["code"] for s in self.unit_statuses if s.get("role") == "free" and not s.get("retired"))

    def free_for(self, code: str, board: str | None = None) -> str:
        """The free status a unit goes back to (Close event): free_status, or its agency set's first free one."""
        mine, free = self.unit_statuses_for(code, board), self.status_for("free")
        return free if free in mine else next((c for c in mine if self.role(c) == "free"), free)

    def call_bound(self, status: str) -> bool:
        """Does the status belong to the call it was set on, so that the unit goes back to free when that call
        closes (#232)? The working ones (dispatched, en route, on scene, committed) and the free ones in
        release_on_close (Cancelled, Cancelled enroute ...). Not out of service, not a plain free one (Available,
        At quarters)."""
        role = self.role(status)
        if role == "free":
            return status in self.release_on_close
        return role != "oos" and status in self._names["unit_statuses"]       # an unknown code: leave it

    @property
    def command_status(self) -> str:
        """Incident command (COMMAND): one unit per event holds it (user, 2026-10-08: "there also can only be
        one inc commander"); '' when the list has no such status."""
        return COMMAND if COMMAND in self.status_ids else ""

    # -- other agencies' units (#219) ----------------------------------------------------------------

    def agency_set(self, code: str, board: str | None = None) -> str:
        """The agency_status_sets set another agency's unit goes through ('' for ours): its own (units.<code>.status_set,
        Settings > Units), else its board's, else the default. board: where the units table has it (Settings may have
        moved it), else the data file's."""
        if self.response(code) != "agency":
            return ""
        a = self.agency_status_sets
        own = (self.units.get(code) or {}).get("status_set")
        if own in a["sets"]:
            return own
        b = self._board_of.get(code, "") if board is None else board
        s = a["boards"].get(b) or a["default"]
        return s if s in a["sets"] else next(iter(a["sets"]))

    def third_party(self, code: str, board: str | None = None) -> bool:
        """A third-party unit (keyholder, utility, police: its set is third_party)? Requested by us, dispatched by someone
        else: on a call Dispatched (never Responding), Dispatch other offered, never moved by automation."""
        s = self.agency_set(code, board)
        return bool(s) and self.agency_status_sets["sets"][s].get("third_party", False)

    @property
    def third_party_only(self) -> tuple[str, ...]:
        """The statuses only a third-party unit may be put in (DO, Dispatch other), the active ones."""
        live = set(self.status_ids)
        return tuple(c for c in self.agency_status_sets.get("third_party_only", ()) if c in live)

    def start_statuses(self, code: str, board: str | None = None) -> tuple[str, ...]:
        """What another agency's unit can go on a call as (Assigned > Add unit): its set's first (Dispatched), and a third
        party's Dispatch other; () for ours."""
        s = self.agency_set(code, board)
        if not s:
            return ()
        first = self.agency_attach_status(s)
        mine = self.agency_codes(s)
        return (first, *(c for c in self.third_party_only if c in mine and c != first)) if self.third_party(code, board) else (first,)

    def agency_codes(self, set_id: str) -> tuple[str, ...]:
        """The set's statuses that are active now (one retired in Settings drops out)."""
        sets = self.agency_status_sets["sets"]
        live = set(self.status_ids)
        return tuple(c for c in (sets.get(set_id) or {}).get("statuses", ()) if c in live)

    def agency_attach_status(self, set_id: str) -> str:
        """What Attach puts the unit on the event as: its set's first working status (Dispatched)."""
        return next((c for c in self.agency_codes(set_id) if self.role(c) not in ("free", "oos")),
                    self.status_for("dispatched"))

    def agency_statuses(self) -> tuple[str, ...]:
        """Every status some agency unit may be put in (the sets together, in status order)."""
        every = {c for s in self.agency_status_sets["sets"] for c in self.agency_codes(s)}
        return tuple(c for c in self.status_ids if c in every)

    def unit_statuses_for(self, code: str, board: str | None = None) -> tuple[str, ...]:
        """What the unit may be put in: ours every status but the third-party ones, another agency's its set."""
        s = self.agency_set(code, board)
        return self.agency_codes(s) if s else tuple(c for c in self.status_ids if c not in self.third_party_only)

    def label(self, status: str, code: str = "", board: str | None = None) -> str:
        """The status's name, or its set's label for another agency's unit (KEYHOLDER: DP 'Notified')."""
        s = self.agency_set(code, board) if code else ""
        return (s and self.agency_status_sets["sets"][s].get("labels", {}).get(status)) or self.name("unit_statuses", status)

    def next_statuses(self, status: str, code: str = "", board: str | None = None) -> tuple[str, ...]:
        """The buttons on a unit that is on an incident (status_flow): what can come next. Without a
        flow in the data file: every status but the current one. Another agency's unit (code): its set's own flow,
        else the flow's steps in its set, else the rest of its set. Ours: never a third-party status (DO)."""
        s = self.agency_set(code, board) if code else ""
        own = self.agency_status_sets["sets"][s].get("flow") if s else None
        if own:
            mine = self.agency_codes(s)
            return tuple(c for c in own.get(status, own.get("*", ())) if c != status and c in mine)
        if not self.status_flow:
            nxt = tuple(c for c in self.status_ids if c != status)
        else:
            nxt = tuple(c for c in self.status_flow.get(status, self.status_flow.get("*", ())) if c != status)
        if not s:
            return tuple(c for c in nxt if c not in self.third_party_only)
        mine = self.agency_codes(s)
        return tuple(c for c in nxt if c in mine) or tuple(c for c in mine if c != status)

    def status_phrase(self, status: str, code: str = "", board: str | None = None) -> str:
        """'On location' -> 'on location' (for 'E63 on location'); another agency's unit: its set's label
        ('KEYHOLDER notified')."""
        n = self.label(status, code, board)
        return n[:1].lower() + n[1:] if n[1:2].islower() or len(n) < 2 else n

    # -- units ------------------------------------------------------------------------------------

    def board_units(self) -> list[tuple[str, str, int]]:
        """(code, board id, sort) for every unit on the boards, in board order."""
        out, k = [], 0
        for b in self.unit_boards:
            for code in b["units"]:
                if code:
                    out.append((code, b["id"], k))
                    k += 1
        return out

    def unit(self, code: str) -> dict:
        u = self.units.get(code, {})
        r = self.response(code)
        return {"kind": u.get("kind", "agency"), "spoken": u.get("spoken") or code, "title": u.get("title", ""),
                "spare": bool(u.get("spare")), "department": u.get("department", ""),
                "mutual_aid": r == "mutual_aid", "response": r, "joint": self.joint_town(code),
                "named": self.named(code)}

    def placeholder(self, code: str) -> bool:
        """A department's placeholder (unit_placeholders: "department dispatched, no unit yet"), not a unit: never
        located, routed or followed, never apparatus in matching or scope; released when its department's unit signs on.
        The one rule (sizeup/cad/sources.py is_placeholder adds a feed's department entries to it)."""
        c = re.sub(r"[\s-]+", "", str(code or ""))
        return bool(self._placeholder and c and self._placeholder.fullmatch(c))

    def placeholder_unit(self, code: str) -> str:
        """The listed placeholder a feed's code stands for when it writes letters after it ("DPT123B": DPT123, the same
        department's), '' for any other code (one listed as written stands for itself)."""
        c = re.sub(r"[\s-]+", "", str(code or "")).upper()
        base = re.sub(r"(?<=\d)[A-Z]+$", "", c)
        return base if base != c and c not in self.units and base in self.units and self.placeholder(c) \
            and self.placeholder(base) else ""

    def department_of(self, code: str) -> str:
        """Whose unit it is: its "department", else its joint-response town, else the home department for a "fire"
        unit that is neither (the data file's definition of PCFD's own apparatus: see the module doc); '' for a
        mutual-aid or agency unit that names none, which never releases a placeholder (no_department lists them)."""
        code = self.placeholder_unit(code) or code
        u = self.units.get(code, {})
        return u.get("department") or self.joint_town(code) or (HOME_DEPARTMENT if self.response(code) == "fire" else "")

    def no_department(self) -> list[str]:
        """Board units with no department to match (mutual aid or another agency naming none): logged at start."""
        return [c for c, _, _ in self.board_units() if not self.placeholder(c) and not self.department_of(c)]

    def named(self, code: str) -> bool:
        """Has a name (a spoken name other than the code, or a title)? Otherwise it shows as its code and
        Settings marks it "meaning to confirm"."""
        u = self.units.get(code, {})
        return bool((u.get("spoken") and u["spoken"] != code) or u.get("title"))

    @property
    def attach_kinds(self) -> tuple[str, ...]:
        """Kinds that are other agencies (EMS, PD, utilities): attached, never dispatched."""
        return tuple(k["id"] for k in self.unit_kinds if k.get("attach_only"))

    def response(self, code: str) -> str:
        """fire | mutual_aid | agency (see the module doc)."""
        return unit_response(self.units.get(code, {}), self.attach_kinds)

    def station(self, code: str) -> str:
        """The firehouse the data file houses it in ('' = not set: the department hasn't said)."""
        return (self.units.get(code) or {}).get("station") or ""

    def joint_town(self, code: str) -> str:
        """'E14' -> 'Rye Brook': the town whose department answers jointly with PCFD ('' = PCFD's own or other)."""
        return next((t for t, j in self.joint_response.items() if code in j["units"]), "")

    @property
    def kind_ids(self) -> tuple[str, ...]:
        return tuple(k["id"] for k in self.unit_kinds)

    @property
    def card_kinds(self) -> tuple[str, ...]:
        """Kinds a run-card slot can ask for: fire apparatus (not attach_only, not by_name: 'other' and the
        mutual-aid requests are sent only when named)."""
        return tuple(k["id"] for k in self.unit_kinds if not k.get("attach_only") and not k.get("by_name"))

    @property
    def any_kinds(self) -> tuple[str, ...]:
        """What a "1 × any" slot takes: the card kinds but a chief officer's car."""
        return tuple(k for k in self.card_kinds if k not in ANY_SKIPS)

    @property
    def departments(self) -> tuple[str, ...]:
        """Who a run card can call in full ({"all": ...}): the home department."""
        return (HOME_DEPARTMENT,)

    def department_apparatus(self, u: dict) -> bool:
        """One of the home department's own apparatus, as "All PCFD" ticks them: a fire unit (not mutual aid,
        not an agency), not a joint-response department's, of a full_response_kinds kind (none listed: any
        card kind), never a by-name kind. u: a unit row (name, kind)."""
        kinds = [k for k in (self.full_response_kinds or self.card_kinds) if k in self.card_kinds]
        return self.response(u["name"]) == "fire" and not self.joint_town(u["name"]) and u["kind"] in kinds

    # -- towns ------------------------------------------------------------------------------------

    def town_of(self, municipality: str) -> str:
        m = (municipality or "").strip()
        return self.geo_town_aliases.get(m.lower(), m)

    def towns_typed(self, text: str) -> list[str]:
        """Towns named in what was typed, longest phrase first ('rye brook' is not also 'rye')."""
        t = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
        out = []
        for alias in sorted(self.geo_town_aliases, key=len, reverse=True):
            if f" {alias} " in t:
                t = t.replace(f" {alias} ", " | ")
                town = self.geo_town_aliases[alias]
                if town not in out:
                    out.append(town)
        return out

    def event_town(self, inc: dict) -> str:
        """Where an event is: its map point's town (the label ends ', Rye Brook'), else a town typed in
        the location ('940 King St, Rye Brook'), else ''. The location as its source gave it (address_raw, a
        feed's or a page's: sources.match_address), never a town the stored address only shows (a jurisdiction,
        a street list's guess: sources.normal_location); a person's address as typed."""
        if inc.get("lat") is not None and "," in (inc.get("geo_label") or ""):
            return self.town_of(inc["geo_label"].rsplit(",", 1)[1])
        typed = self.towns_typed(inc.get("address_raw") or inc.get("address") or "")
        return typed[0] if typed else ""

    def joint_call(self, inc: dict) -> str:
        """'Rye Brook' when the event is in a joint-response town (their call: their units go first)."""
        t = self.event_town(inc)
        return t if t in self.joint_response else ""

    def town_rank(self, municipality: str) -> int:
        town = self.town_of(municipality)
        return self.geo_town_order.index(town) if town in self.geo_town_order else len(self.geo_town_order)

    # -- for the page -------------------------------------------------------------------------------

    def public(self) -> dict:
        return {"event_types": [dict(x) for x in self.event_types],
                "event_subtypes": [dict(x) for x in self.event_subtypes],
                "type_subtypes": {k: list(v) for k, v in self.type_subtypes.items()},
                "dispositions": [dict(x) for x in self.dispositions],
                "received_via": [dict(x) for x in self.received_via], "event_class": self.event_class,
                "event_notice": self.event_notice,
                "unit_statuses": [dict(s) for s in self.unit_statuses], "event_statuses": self.event_statuses,
                "agency_statuses": list(self.agency_statuses()), "command_status": self.command_status,
                "agency_status_sets": {"default": self.agency_status_sets["default"],
                                       "boards": dict(self.agency_status_sets["boards"]),
                                       "third_party_only": list(self.third_party_only),
                                       "sets": {k: {"statuses": list(self.agency_codes(k)), "labels": dict(v.get("labels", {})),
                                                    "title": v.get("title") or k, "third_party": bool(v.get("third_party"))}
                                                for k, v in self.agency_status_sets["sets"].items()}},
                "unit_event_cell": self.unit_event_cell, "unit_kinds": [dict(k) for k in self.unit_kinds],
                "unit_boards": [dict(b, units=list(b["units"])) for b in self.unit_boards],
                "spoken": self.spoken, "geo_town_order": list(self.geo_town_order),
                "joint_response": {t: {"tag": j["tag"], "units": list(j["units"]), "quick_add": list(j["quick_add"])}
                                   for t, j in self.joint_response.items()},
                "full_response": self.wording.get("full_response", ""),
                "full_response_kinds": list(self.full_response_kinds),
                "home_department": HOME_DEPARTMENT,
                "status_flow": {k: list(v) for k, v in self.status_flow.items()},
                "free_status": self.status_for("free"),
                "type_subtypes_partial": self.type_subtypes_partial,
                "location_qualifiers": [dict(q) for q in self.location_qualifiers],
                "notification_kinds": [dict(k) for k in self.notification_kinds],
                "source": _shown_path(self.path)}


BOARD_META = ("group_by", "rest_title", "folded")


def board_meta(b: dict) -> dict:
    """How a board shows (not which units): group_by "kind", rest_title, folded."""
    out = {}
    if b.get("group_by") == "kind":
        out["group_by"] = "kind"
    if b.get("rest_title"):
        out["rest_title"] = str(b["rest_title"])
    if b.get("folded"):
        out["folded"] = True
    return out


def unit_response(u: dict, attach_kinds) -> str:
    r = u.get("response")
    if r in RESPONSES:
        return r
    if u.get("mutual_aid"):
        return "mutual_aid"
    return "agency" if u.get("kind", "agency") in attach_kinds else "fire"


def _shown_path(p: str) -> str:
    try:
        return str(Path(p).resolve().relative_to(ROOT))
    except ValueError:
        return p


def _items(d: dict, k: str, where: str, pattern: re.Pattern, extra=()) -> tuple[dict, ...]:
    extra = tuple(extra) + ("confirm",)
    """A list of {code, name, ...} (or plain strings: code = name), codes unique and well formed."""
    v = d.get(k)
    if not isinstance(v, list) or not v:
        raise ListsError(f"{where}: {k} must be a non-empty list")
    out, seen = [], set()
    for i, x in enumerate(v):
        if isinstance(x, str):
            x = {"code": x}
        if not isinstance(x, dict) or not isinstance(x.get("code"), str):
            raise ListsError(f"{where}: {k}[{i}]: a code (text) or {{code, name}}")
        code = x["code"].strip()
        if not pattern.fullmatch(code):
            raise ListsError(f"{where}: {k}[{i}]: {code!r} is not an UPPERCASE code")
        if code in seen:
            raise ListsError(f"{where}: {k} lists {code!r} twice")
        seen.add(code)
        item = {"code": code, "name": str(x.get("name") or code).strip()}
        if x.get("retired"):
            item["retired"] = True
        for e in extra:
            if e in x and x[e] not in (None, ""):
                item[e] = x[e]
        for c in ("color", "bg", "fg"):
            if c in item and not (isinstance(item[c], str) and COLOR.fullmatch(item[c])):
                raise ListsError(f"{where}: {k}[{i}].{c}: #rrggbb")
        out.append(item)
    return tuple(out)


def read(path: str | Path | None = None) -> dict:
    """The data file as it is (the defaults), unchecked."""
    path = Path(path) if path else DEFAULT_PATH
    try:
        d = json.loads(path.read_text())
    except OSError as e:
        raise ListsError(f"{path}: cannot read ({e.strerror or e})") from None
    except ValueError as e:
        raise ListsError(f"{path}: not JSON ({e})") from None
    if not isinstance(d, dict):
        raise ListsError(f"{path}: a JSON object expected")
    return d


def load(path: str | Path | None = None) -> Lists:
    path = Path(path) if path else DEFAULT_PATH
    return build(read(path), str(path), path)


def build(d: dict, where: str, path: str | Path = "") -> Lists:
    """The lists from the file's contents (or the defaults with the Settings edits laid over)."""
    types = _items(d, "event_types", where, CODE, ("color", "help"))
    subtypes = _items(d, "event_subtypes", where, CODE, ("help",))
    dispositions = tuple(dict(x, system=True) if x["code"] in SYSTEM_DISPOSITIONS else x
                         for x in _items(d, "dispositions", where, LONG_CODE))
    received = _items(d, "received_via", where, LONG_CODE)
    statuses = _items(d, "unit_statuses", where, LONG_CODE, ("role", "bg", "fg"))
    quals = _qualifiers(d, where)
    kinds_n = _items(d if d.get("notification_kinds") is not None else {"notification_kinds": [dict(k) for k in DEFAULT_NOTIF_KINDS]},
                     "notification_kinds", where, CODE)
    type_codes, sub_codes = {t["code"] for t in types}, {s["code"] for s in subtypes}
    for x in types + subtypes + dispositions + received + statuses:
        if "confirm" in x and not isinstance(x["confirm"], str):
            raise ListsError(f"{where}: {x['code']}.confirm: text (why it is to confirm)")
        if "help" in x and not (isinstance(x["help"], str) and len(x["help"]) <= 600):   # the definition (#105)
            raise ListsError(f"{where}: {x['code']}.help: text, up to 600 characters")

    ts = d.get("type_subtypes") or {}
    if not isinstance(ts, dict):
        raise ListsError(f"{where}: type_subtypes must be an object (TYPE -> [SUBTYPE, ...])")
    type_subtypes = {}
    for t, subs in ts.items():
        if t not in type_codes:
            raise ListsError(f"{where}: type_subtypes: {t!r} is not in event_types")
        if not isinstance(subs, list) or any(s not in sub_codes for s in subs if s != ""):
            raise ListsError(f"{where}: type_subtypes[{t!r}]: a list of event_subtypes codes")
        type_subtypes[t] = tuple(s for s in subs if s)          # "": no subtype (always allowed)
    tsp = d.get("type_subtypes_partial") or {}
    if not isinstance(tsp, dict) or not isinstance(tsp.get("given", []), list) or not isinstance(tsp.get("confirm", {}), dict):
        raise ListsError(f"{where}: type_subtypes_partial: {{given: [types], confirm: {{type: why}}}}")
    tsp = {"given": [t for t in tsp.get("given", []) if t in type_codes],
           "confirm": {t: str(v) for t, v in tsp.get("confirm", {}).items() if t in type_codes}}

    def check_key(k: str, what: str) -> None:
        t, _, s = k.partition("/")
        if t not in type_codes or (s and s not in sub_codes):
            raise ListsError(f"{where}: {what}: {k!r} is not TYPE or TYPE/SUBTYPE from the lists")

    def rules(name: str, values: tuple) -> dict:            # TYPE, TYPE/SUBTYPE or */SUBTYPE -> one of `values`
        out = {}
        for k, v in (d.get(name) or {}).items():
            if v not in values:
                raise ListsError(f"{where}: {name}[{k!r}]: {values[0]} or {values[1]}")
            if k.startswith("*/"):
                if k[2:] not in sub_codes:
                    raise ListsError(f"{where}: {name}: {k!r}: {k[2:]!r} is not in event_subtypes")
            else:
                check_key(k, name)
            out[k] = v
        return out

    event_class = rules("event_class", CLASSES)
    event_notice = rules("event_notice", NOTICE_CLASSES)
    notice_choices = dict(d.get("notice_choices") or {})
    for k, v in notice_choices.items():
        if not (isinstance(v, dict) and set(v) <= set(NOTICE_CHOICE) and isinstance(v.get("stays", False), bool)
                and v.get("about", "building") in NOTICE_ABOUT):
            raise ListsError(f"{where}: notice_choices[{k!r}]: stays true or false, about one of {', '.join(NOTICE_ABOUT)}")

    for i, s in enumerate(statuses):
        if s.get("role", "") not in ("",) + ROLES:
            raise ListsError(f"{where}: unit_statuses[{i}].role: one of {', '.join(ROLES)} (or none)")
    for need in ("free", "oos", "dispatched"):
        if not any(s.get("role") == need and not s.get("retired") for s in statuses):
            raise ListsError(f"{where}: unit_statuses: one status needs role {need!r}")

    es = d.get("event_statuses") or {}
    event_statuses = {}
    for st in EVENT_STATUSES:
        v = es.get(st) or {}
        event_statuses[st] = {"name": str(v.get("name") or st.capitalize()), "bg": str(v.get("bg") or ""),
                              "fg": str(v.get("fg") or "")}

    kinds = d.get("unit_kinds") or []
    if not kinds or not all(isinstance(k, dict) and isinstance(k.get("id"), str) for k in kinds):
        raise ListsError(f"{where}: unit_kinds: a list of {{id, label}}")
    kind_ids = {k["id"] for k in kinds}
    if any("|" in k for k in kind_ids):
        raise ListsError(f"{where}: unit_kinds: an id can't contain |")
    if ANY_KIND in kind_ids:
        raise ListsError(f"{where}: unit_kinds: {ANY_KIND!r} is taken (a run card's \"any apparatus\")")
    attach_kinds = {k["id"] for k in kinds if k.get("attach_only")}
    card_kinds = {k["id"] for k in kinds if not k.get("attach_only") and not k.get("by_name")}

    boards, seen, seen_up = [], set(), set()
    for i, b in enumerate(d.get("unit_boards") or []):
        if not isinstance(b, dict) or not isinstance(b.get("units"), list):
            raise ListsError(f"{where}: unit_boards[{i}]: an object with a units list")
        for code in b["units"]:
            if code is None:
                continue
            if not isinstance(code, str) or not UNIT_CODE.fullmatch(code):
                raise ListsError(f"{where}: unit_boards[{i}]: {code!r} is not a unit code")
            if code in seen or code.upper() in seen_up:
                raise ListsError(f"{where}: unit_boards: {code!r} is on the boards twice")
            seen.add(code)
            seen_up.add(code.upper())
        board = {"id": str(b.get("id") or f"board{i}"), "title": str(b.get("title") or ""), "units": list(b["units"])}
        board.update(board_meta(b))
        boards.append(board)
    if not seen:
        raise ListsError(f"{where}: unit_boards: no units")

    units = d.get("units") or {}
    for code, u in units.items():
        if not isinstance(u, dict):
            raise ListsError(f"{where}: units[{code!r}]: an object")
        if u.get("kind", "agency") not in kind_ids:
            raise ListsError(f"{where}: units[{code!r}].kind: one of {', '.join(sorted(kind_ids))}")
        if u.get("response") not in (None, "") + RESPONSES:
            raise ListsError(f"{where}: units[{code!r}].response: one of {', '.join(RESPONSES)}")
        if not isinstance(u.get("station", ""), str):
            raise ListsError(f"{where}: units[{code!r}].station: a firehouse name (text)")
        if not isinstance(u.get("status_set", ""), str):    # a set no longer there: the board's (agency_set)
            raise ListsError(f"{where}: units[{code!r}].status_set: an agency_status_sets set id")

    def agency(code: str) -> bool:
        return unit_response(units.get(code, {}), attach_kinds) == "agency"

    spoken = d.get("spoken") or {}
    for k, v in spoken.items():
        if k.startswith("*/"):
            if k[2:] not in sub_codes:
                raise ListsError(f"{where}: spoken: {k!r}: {k[2:]!r} is not in event_subtypes")
        else:
            check_key(k, "spoken")
        if not isinstance(v, str) or not v.strip():
            raise ListsError(f"{where}: spoken[{k!r}]: text")
        if "{" in v.replace("{type}", "") or "}" in v.replace("{type}", "") or ("{type}" in v and "/" not in k):
            raise ListsError(f"{where}: spoken[{k!r}]: the only placeholder is {{type}}, in a subtype's phrase")

    cards = d.get("run_cards") or []
    for i, c in enumerate(cards):
        if not isinstance(c, dict) or not isinstance(c.get("slots"), list):
            raise ListsError(f"{where}: run_cards[{i}]: an object with type and slots")
        check_key(str(c.get("type", "")), f"run_cards[{i}].type")
        if not isinstance(c.get("remarks", ""), str) or len(c.get("remarks", "")) > 300:
            raise ListsError(f"{where}: run_cards[{i}].remarks: text, up to 300 characters")
        if not isinstance(c.get("confirmed", ""), str) or len(c.get("confirmed", "")) > 200:   # the department's own (#105)
            raise ListsError(f"{where}: run_cards[{i}].confirmed: text (who confirmed it, when), up to 200 characters")
        if sum(1 for s in c["slots"] if isinstance(s, dict) and "all" in s) > 1:
            raise ListsError(f"{where}: run_cards[{i}]: one full department per card")
        for s in c["slots"]:
            if not isinstance(s, dict):
                raise ListsError(f"{where}: run_cards[{i}]: a slot is an object")
            if "all" in s:
                if s["all"] != HOME_DEPARTMENT:
                    raise ListsError(f"{where}: run_cards[{i}]: all: {HOME_DEPARTMENT!r} (the only full department)")
                continue
                raise ListsError(f"{where}: run_cards[{i}]: unit {s['unit']!r} is not on the boards")
            if s.get("unit") and agency(s["unit"]):
                raise ListsError(f"{where}: run_cards[{i}]: {s['unit']!r} is another agency's unit (never on a run card)")
            if not s.get("unit") and s.get("kind") != ANY_KIND and not set(str(s.get("kind", "")).split("|")) <= card_kinds:
                raise ListsError(f"{where}: run_cards[{i}]: kind {s.get('kind')!r} is not a fire apparatus kind in unit_kinds")

    from sizeup.cad.dispatcher import WORDING
    dw = d.get("dispatch_wording") or {}
    wording = {}
    dummy = dict.fromkeys(("department", "units", "location", "type", "type_bare", "already", "info", "change",
                           "respond", "time", "full", "Full", "status", "remarks", "joint"), "x")
    for k, v in dw.items():
        if k in WORDING:
            if not isinstance(v, str) or not v.strip():
                raise ListsError(f"{where}: dispatch_wording.{k}: text")
            try:
                v.format(**dummy)
            except (KeyError, IndexError, ValueError) as e:
                raise ListsError(f"{where}: dispatch_wording.{k}: unknown or broken placeholder ({e})") from None
            wording[k] = v
    codes = {s["code"] for s in statuses}
    flow: dict[str, tuple[str, ...]] = {}
    for k, v in (d.get("status_flow") or {}).items():
        if (k != "*" and k not in codes) or not isinstance(v, list) or not set(v) <= codes:
            raise ListsError(f"{where}: status_flow[{k!r}]: a unit_statuses code (or \"*\") -> a list of unit_statuses codes")
        flow[k] = tuple(v)
    free_status = d.get("free_status") or ""
    if free_status and free_status not in codes:
        raise ListsError(f"{where}: free_status: {free_status!r} is not in unit_statuses")
    rel = d.get("release_on_close") or []
    if not isinstance(rel, list) or not all(isinstance(c, str) for c in rel):
        raise ListsError(f"{where}: release_on_close: a list of unit_statuses codes")
    role_of = {s["code"]: s.get("role", "") for s in statuses}
    # Lenient on purpose: a status deleted in Settings, or no longer free, simply drops out.
    release = tuple(c for c in rel if role_of.get(c) == "free" and c != free_status)
    already = tuple(dw.get("already_statuses") or ())
    if not set(already) <= {s["code"] for s in statuses}:
        raise ListsError(f"{where}: dispatch_wording.already_statuses: codes from unit_statuses")
    fr_kinds = tuple(dw.get("full_response_kinds") or ())
    if not set(fr_kinds) <= kind_ids - attach_kinds:
        raise ListsError(f"{where}: dispatch_wording.full_response_kinds: fire apparatus ids from unit_kinds")

    agency_sets = _agency_sets(d.get("agency_status_sets"), statuses, {b["id"] for b in boards}, where)

    joint = {}
    for town, j in (d.get("joint_response") or {}).items():
        if isinstance(j, list):
            j = {"units": j}
        if not isinstance(j, dict) or not isinstance(j.get("units"), list) or not j["units"]:
            raise ListsError(f"{where}: joint_response[{town!r}]: a list of unit codes, or {{tag, units, quick_add}}")
        codes = tuple(str(c) for c in j["units"])
        quick = tuple(str(c) for c in (j.get("quick_add") or codes))
        for c in codes + quick:
            if c not in units:
                raise ListsError(f"{where}: joint_response[{town!r}]: {c!r} is not in units")
            if unit_response(units[c], attach_kinds) != "fire":
                raise ListsError(f"{where}: joint_response[{town!r}]: {c!r} is mutual aid or an agency (joint units are direct)")
        if not set(quick) <= set(codes):
            raise ListsError(f"{where}: joint_response[{town!r}].quick_add: codes from its units")
        tag = str(j.get("tag") or "".join(w[0] for w in str(town).split()).upper())
        joint[str(town)] = {"tag": tag, "units": codes, "quick_add": quick}

    only = dw.get("lead_in_joint_only") or {}
    if not isinstance(only, dict) or not all(t in joint and isinstance(v, str) and v.strip() for t, v in only.items()):
        raise ListsError(f"{where}: dispatch_wording.lead_in_joint_only: joint_response town -> text")
    tones = {}
    for town, t in (d.get("dispatch_tones") or {}).items():
        ok = t is None or (isinstance(t, list) and 0 < len(t) <= 8 and all(
            isinstance(x, list) and len(x) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in x)
            and 100 <= x[0] <= 4000 and 0 < x[1] <= 10 for x in t))
        if town not in joint or not ok:
            raise ListsError(f"{where}: dispatch_tones[{town!r}]: a joint_response town -> null or [[hz, seconds], ...]")
        tones[town] = [tuple(float(v) for v in x) for x in t] if t else None

    ph = d.get("unit_placeholders") or ""
    try:
        if not isinstance(ph, str) or len(ph) > 200:
            raise re.error("not text")
        re.compile(ph)
    except re.error:
        raise ListsError(f"{where}: unit_placeholders: a regular expression for placeholder codes") from None

    full = _full_department(d.get("full_department"), where)

    order = tuple(str(t) for t in d.get("geo_town_order") or [])
    aliases = {str(k).lower(): str(v) for k, v in (d.get("geo_town_aliases") or {}).items()}
    for t in order:
        aliases.setdefault(t.lower(), t)

    return Lists(event_types=types, event_subtypes=subtypes, type_subtypes=type_subtypes, dispositions=dispositions,
                 received_via=received, event_class=event_class, event_notice=event_notice, notice_choices=notice_choices, unit_statuses=statuses, event_statuses=event_statuses,
                 unit_kinds=tuple({"id": k["id"], "label": str(k.get("label") or k["id"]), "attach_only": bool(k.get("attach_only")),
                                   "by_name": bool(k.get("by_name"))} for k in kinds),
                 unit_boards=tuple(boards), units=units, spoken=dict(spoken), run_cards=tuple(cards),
                 geo_town_order=order, geo_town_aliases=aliases, unit_event_cell=dict(d.get("unit_event_cell") or {}),
                 wording=dict(WORDING, **wording), already_statuses=already, joint_response=joint, full_response_kinds=fr_kinds,
                 status_flow=flow,
                 lead_in_joint_only={str(t): str(v) for t, v in only.items()}, dispatch_tones=tones,
                 free_status=free_status, release_on_close=release, type_subtypes_partial=tsp, agency_status_sets=agency_sets,
                 unit_placeholders=ph, full_department=full, location_qualifiers=quals, notification_kinds=kinds_n, path=str(path))


def _full_department(v, where: str) -> dict:
    """The rigs a full department response puts on (sizeup/cad/fulldept.py), per department: "always" each goes,
    "spare_for_engines" one goes for an engine out of service, each of "pairs" [first, second] sends one. A code no
    longer a fire unit of the board (removed or changed in Settings) is skipped when used."""
    out, seen = {}, set()
    if v is None:
        return out
    if not isinstance(v, dict):
        raise ListsError(f"{where}: full_department: department -> {{always, spare_for_engines, pairs}}")
    for dept, x in v.items():
        what = f"{where}: full_department[{dept!r}]"
        if not isinstance(x, dict) or set(x) - {"always", "spare_for_engines", "pairs"}:
            raise ListsError(f"{what}: {{always, spare_for_engines, pairs}}")
        always, spares, pairs = x.get("always") or [], x.get("spare_for_engines") or [], x.get("pairs") or []
        if not all(isinstance(y, list) for y in (always, spares, pairs)) \
                or not all(isinstance(p, list) and len(p) == 2 for p in pairs):
            raise ListsError(f"{what}: always and spare_for_engines are lists of codes, pairs [first, second]")
        codes = [*always, *spares, *(c for p in pairs for c in p)]
        for c in codes:
            if not isinstance(c, str) or c in seen:
                raise ListsError(f"{what}: {c!r}: a unit code, named once")
            seen.add(c)
        out[str(dept)] = {"always": tuple(always), "spare_for_engines": tuple(spares),
                          "pairs": tuple(tuple(p) for p in pairs)}
    return out


def _qualifiers(d: dict, where: str) -> tuple[dict, ...]:
    """location_qualifiers checked: a code, a name, a short form (the text) and a spoken form (words, lower case), each
    short form and spoken form once. Not in the file: DEFAULT_QUALIFIERS."""
    if d.get("location_qualifiers") is None:
        d = {"location_qualifiers": [dict(q) for q in DEFAULT_QUALIFIERS]}
    out = _items(d, "location_qualifiers", where, CODE, ("short", "spoken"))
    seen: dict[str, set] = {"short": set(), "spoken": set()}
    forms: dict[str, str] = {}                     # every form, any case -> its item: one meaning each
    for i, q in enumerate(out):
        w = f"{where}: location_qualifiers[{i}]"
        short, spoken = q.get("short"), q.get("spoken")
        if not isinstance(short, str) or not QUAL_SHORT.fullmatch(short.strip()):
            raise ListsError(f"{w}.short: up to {QUAL_SHORT_MAX} letters, digits, / & . - (\"IFO\")")
        if not isinstance(spoken, str) or not QUAL_SPOKEN.fullmatch(" ".join(spoken.split()).lower()):
            raise ListsError(f"{w}.spoken: up to {QUAL_SPOKEN_MAX} letters, as said (\"in front of\")")
        q["short"], q["spoken"] = short.strip(), " ".join(spoken.split()).lower()
        for k in ("short", "spoken"):
            if q[k].lower() in seen[k]:
                raise ListsError(f"{w}.{k}: {q[k]!r} twice")
            seen[k].add(q[k].lower())
        for k in ("code", "name", "short", "spoken"):
            other = forms.setdefault(q[k].lower(), q["code"])
            if other != q["code"]:
                raise ListsError(f"{w}.{k}: {q[k]!r} is {other}'s already")
    return out


def _agency_sets(v, statuses: tuple[dict, ...], board_ids: set[str], where: str) -> dict:
    """agency_status_sets checked: {default, sets: {id: {statuses, labels}}, boards: {board: set}} ({} = none given)."""
    if not v:
        return {}
    w = f"{where}: agency_status_sets"
    if not isinstance(v, dict) or not isinstance(v.get("sets"), dict) or not v["sets"]:
        raise ListsError(f"{w}: {{default, sets: {{id: {{statuses, labels}}}}, boards: {{board: set}}}}")
    role = {s["code"]: s.get("role", "") for s in statuses}
    sets = {}
    for k, s in v["sets"].items():
        if not isinstance(s, dict) or not isinstance(s.get("statuses"), list) or not s["statuses"]:
            raise ListsError(f"{w}.sets[{k!r}]: {{statuses: [codes], labels?}}")
        bad = [c for c in s["statuses"] if c not in role]
        if bad:
            raise ListsError(f"{w}.sets[{k!r}]: {', '.join(map(str, bad))} not in unit_statuses")
        if len(set(s["statuses"])) != len(s["statuses"]):
            raise ListsError(f"{w}.sets[{k!r}]: a status twice")
        if role[s["statuses"][0]] in ("free", "oos"):
            raise ListsError(f"{w}.sets[{k!r}]: the first status (what Attach sets) can't be free or out of service")
        if not any(role[c] == "free" for c in s["statuses"]):
            raise ListsError(f"{w}.sets[{k!r}]: needs a free status (to clear the unit)")
        labels = s.get("labels") or {}
        if not isinstance(labels, dict) or not all(c in s["statuses"] and isinstance(t, str) and 0 < len(t.strip()) <= 40
                                                   for c, t in labels.items()):
            raise ListsError(f"{w}.sets[{k!r}].labels: a status of the set -> its name there (text)")
        flow = s.get("flow") or {}
        if not isinstance(flow, dict) or not all((c == "*" or c in s["statuses"]) and isinstance(n, list)
                                                 and all(x in s["statuses"] for x in n) for c, n in flow.items()):
            raise ListsError(f"{w}.sets[{k!r}].flow: a status of the set (or \"*\") -> the set's statuses offered next")
        title = s.get("title") or ""
        if not isinstance(title, str) or len(title) > 40:
            raise ListsError(f"{w}.sets[{k!r}].title: text (up to 40)")
        sets[str(k)] = {"statuses": tuple(s["statuses"]), "labels": {c: t.strip() for c, t in labels.items()},
                        "flow": {c: tuple(n) for c, n in flow.items()}, "title": title.strip() or str(k),
                        "third_party": bool(s.get("third_party"))}
    default = v.get("default") or next(iter(sets))
    if default not in sets:
        raise ListsError(f"{w}.default: {default!r} is not one of the sets")
    boards = v.get("boards") or {}
    if not isinstance(boards, dict) or not all(b in board_ids and s in sets for b, s in boards.items()):
        raise ListsError(f"{w}.boards: a unit_boards id -> one of the sets")
    only = v.get("third_party_only") or []
    if not isinstance(only, list) or not all(c in role for c in only):
        raise ListsError(f"{w}.third_party_only: unit_statuses codes")
    for k, s in sets.items():
        stray = [c for c in s["statuses"] if c in only and not s["third_party"]]
        if stray:
            raise ListsError(f"{w}.sets[{k!r}]: {', '.join(stray)} is third-party only (a third_party set's)")
    return {"default": default, "sets": sets, "boards": dict(boards), "third_party_only": tuple(only)}
