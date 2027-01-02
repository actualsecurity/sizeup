"""The Intel page (static/intel-page.js, /cad#intel): every radio intel event at every level and status, pushed or not,
and why one wasn't pushed. Admin decision, 2026-11-25: "a page in the app where we can view these intel events even if
they do not trigger". Anyone signed in reads it, as the console's intel card (sourcekeys.may_see_context, the API's
gate); names and PII as the events have them; nothing here leaves the hub.

    GET /api/cad/intel/list?from=&to=&range=&level=&category=&source=&system=&decided=&held=&status=&q=&tag=&review=&page=&size=&upto=
        from / to: a date (2026-11-01, the CAD's time zone; "to" a whole day) or unix seconds; no from: the range back
        from to (or now): range 24h (the default) | 7d | 30d | all (every event kept: SPAN_MAX_S); the review queue:
        every event kept. q: words in its notes; tag: a note's tag; review=1: a note tagged for a rule or model change
        (notes.REVIEW_TAGS) not yet done (sizeup/intel/notes.py). upto: an event id, the newest a page may hold (the
        first page's answer's, sent with the pages after it: an event saved while paging never shifts a row onto the
        next page twice).
        {events: [row], total, page, size, since, until, range, older, upto, facets: {categories, sources, systems},
        held: [{key, label, tip}], map_rev}. Newest first (first_at, then id), PAGE_SIZE a page (at most PAGE_MAX), on
        intel_events_first. range: the range applied ("" with a from or to date, or the notes' filters: the dates
        are the range); older: the filters' events kept before since (what a longer range would add), counted only
        for the last page (where the page shows it; else null) and at most OLDER_MAX (older_more: more than that); 0
        for the review queue. upto: the id given, else the newest event's, read before anything else: every count
        and row of the answer is of the events up to it. Paging gives each row exactly once while an event's
        membership of the filters doesn't change between the page reads (OFFSET paging: a row that leaves or joins
        the filters meanwhile, a dismiss under status=open, can still move by one). map_rev: an event saved or dismissed (events.py; never a vote or a delivery): the
        page's map reads again only when it or the total moved.
    GET /api/cad/intel/list?map=1&<the same filters>
        the Intel page's map (#937): every placed event of the filters, all pages, newest first, at most MAP_MAX;
        {pins: [{id, lat, lon, precision, radius_m, confirmed, level, category, label, held}], placed, unplaced,
        limit, since, until, corrected}. held: the reason's short label ("" pushed). Unplaced events are counted, never
        pinned. corrected: [{id, lat, lon, label, precision}]: the place a note picked for an event of the filters (the
        latest; sizeup/intel/notes.py), placed by the engine or not: drawn apart from its pin (static/intel-map.js).
        map_rev moves with a note's picked place too.
    GET /api/cad/intel/search?where=&text=&from=&to=
        Search's opt-in Intel events (#937, static/search-view.js): Search's time, area and words. The range's newest
        SEARCH_SCAN events read (intel_events_first, off the store's lock: the calls search's read-only connection;
        none given: every event kept), the area and the words applied to them here, the newest SEARCH_MAX matches
        returned. where: each word whole in the place or town (a street type either way: "road" / "rd"); text: each
        word (a prefix) in the category's label, the place or a transcript of the event (only those events'
        transmissions, by id: every one of them and their corrected text, not only More info's last 12). {events: [{id, at, status, category, label, pack_label, level, held, place,
        precision, confirmed, town, lat, lon, radius_m, matched}], total, more, limit, scanned, capped, since, until}.
        matched: where the words were (category, place, radio); never the words heard. With words, the transcripts are
        read only for the words the label and place leave open, WORD_CHUNK events at a time, and no further once past
        SEARCH_MAX matches (more: the total is a floor).

A row (terse; the page shows it as is):

    id, at (first_at), last_at, status, pack, pack_label, category, label, level, would, what, score_level, parts
    ([[rule id, weight]]), decided, source_key, source (its name: source_name()), system, place, precision, confirmed,
    town, lat, lon, radius_m (null / 0 when unplaced), held ({key, label, detail} | None when pushed), pushed_at, n
    (transmissions), votes ({verdict: n}), mine (this reader's verdicts), near_incident, incident_id, siblings
    ([{id, at, category, label}]: the other events in its window), calls ([{at, n, consoles}]: the calls in it
    that are no event, console_calls()): both neighbours()

level      what happened: push (pushed_at set), held (at push, not pushed: the policy's or the sink's reason), else
           its mode: map, log, shadow
would      the level it would have had if not held ("" when the same or unknown): an engine hold (held at log: out of
           area, unplaced, the FD there ...) gives back the rung its rules reach (engine._event_mode; the model's own
           event: its pack's and category's lowest); a model event capped at map, the same
decided    rules | model | both: its rules list, model.* / infer.* (the model behind the rules, backing.py; the LLM
           stage, infer.py) against every other rule (cues and dampers too)
held       why it didn't push: HELD_SQL, one CASE over the row (the same expression filters ?held=, so a filtered page
           is what its rows say). Event.suppressed first (every value the engine and the policy write: SUPPRESSED),
           else from its mode and status by today's settings (DERIVED): the pack's or the category's mode, the
           model's cap (uncorroborated: no dispatch cue or rule word of its category and no confirmed place, backing.py
           _corroborated), the rules' own rung, shadow; at push with no reason, its status (dismissed, expired, ended)

siblings   the other events on its source (any pack, category, level or status) whose first_at..last_at is within
           SIBLING_S (±10 min: More info's Timeline, the admin's "window") of its own, the nearest SIBLINGS_MAX, oldest
           first.
calls      the calls in that window that are no event (console_calls(): a labelled dispatch console's transmissions
           in no event, not an event row's answer, grouped by pair and time), [{at, n, consoles}]: a call no rule
           raised still shows ("2 other calls"). Both from neighbours(): per source of the page, its rows' windows
           merged, one read of the events and one of the transmissions (a word count, never the text) per span, on
           Search's read-only connection.

Airport pre-alerts (#1462, airrows.py) are rows of the same list, map and Search (never the export): id negative, with
kind "airport", pid (the pre-alert's), intel_id (its twin event: votes and notes), ended ({code, words, at, note} |
None) and event ({id, number} | None); a label "Airport alert N" for 60 Control's levels. upto_air: upto's twin for them
(the newest pre-alert id a page may hold). A read of them that fails leaves the events listed as before.

The other pre-alerts (#1624, prerows.py: possible incoming, phone ringing, incoming page) are rows of the same list and
Search the same way, in their own id ranges, with kind "phone" | "radio", pid, ended, event and page; upto_pre
("<prealerts id>.<incoming id>"): upto's twin for them. They have no place, score, votes or notes.

Source names come from one helper, source_name() (the radio log's channel per source key, comms.sources_seen: the
Radio page's own), so a Settings > Radios name resolver can replace it in one place.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timedelta

from sizeup.cad.store import TZ, CadError
from sizeup.intel import airrows, prerows
from sizeup.geo.normalize import EXPAND, STREET_TYPES
from sizeup.intel.events import MODEL_PREFIXES, VOTE_ROWS, decided_of
from sizeup.intel.airport import shown as air_shown
from sizeup.intel.model import lowest, mode_rank, shown_place, talkers_of

PAGE_SIZE = 50
PAGE_MAX = 100
MAP_MAX = 2000                     # the map's pins: the newest of the filters (the rest counted)
SEARCH_MAX = 100                   # Search's intel matches returned (the rest counted)
CALL_SPAN_S = 180.0                # console_calls(): a group is never longer than this (one call's exchange)
CHAIN_S = 25.0                     # _own(): an event row's conversation, each transmission this close to the one before
TX_PAGE = 5000                     # neighbours(): a span's transmissions read this many at a time ...
TX_MAX = 50000                     # ... and at most this many (beyond: the row's neighbours say "truncated")
# a transcript's word count in SQL (its spaces + 1): neighbours() never reads the words themselves
WORDS_SQL = ("(CASE WHEN length(trim(COALESCE(text, ''))) = 0 THEN 0 ELSE length(trim(text)) - "
             "length(replace(trim(text), ' ', '')) + 1 END)")
CALL_WORDS = 4                     # console_calls(): a group is a call when one of its transmissions says this many words
SIBLINGS_MAX = 20                  # a row's other calls in its window (siblings()): the nearest this many
SEARCH_SCAN = 5000                 # ... out of the range's newest this many events
SEARCH_WORDS = 8
WORD_CHUNK = 500                   # ... looked through for words this many at a time, newest first
DEFAULT_S = 24 * 3600
SIBLING_S = 600.0                  # an event's window for its other calls: More info's Timeline's (context_bundle
                                   # WINDOW_S["intel"]: ±10 min, what the admin reads as "the window")
FACET_S = 300                      # the filters' choices: read again when the range moved this far (or the events changed)
SPAN_MAX_S = 92 * 86400            # events are kept 90 days (events.py KEEP_EVENTS_S)
NOTES_SPAN_S = 367 * 86400         # ... and a year with a note (KEEP_NOTES_S): the review queue's default range
OLDER_MAX = 1000                   # the older count's cap (a LIMIT under the COUNT: "1000+")
RANGES = {"24h": DEFAULT_S, "7d": 7 * 86400, "30d": 30 * 86400, "all": SPAN_MAX_S}    # ?range= (no from date)
LEVELS = ("push", "held", "map", "log", "shadow")
DECIDED = ("rules", "model", "both")
STATUSES = ("open", "ended", "expired", "dismissed")

# Event.suppressed: every value the engine (_hold, _hw_hold, _fire, _after) and the policy (decide) write, its short
# label and its hover. A value not here (a later engine's) shows as itself.
SUPPRESSED = {
    "unplaced": ("unplaced", "No place a crew can drive to yet (a category that needs one; a highway crash with no "
                             "exit, marker or route)"),
    "out_of_area": ("out of area", "Its place, or the towns its words name, outside the source's towns, the pack's area "
                                   "or (a highway crash) our district's stretch"),
    "town": ("map only", "Its town is one the pack keeps on the map (map_only_towns), not near our district, and not a "
                         "safety category: no push"),
    "near_incident": ("our call", "At one of our own open incidents: the job we already have, linked"),
    "placed_late": ("placed late", "Its place came more than 5 min after the call-out: too late for a pre-alert"),
    "fd_on_scene": ("FD on scene", "A fire-related call the FD was already on scene at"),
    "fd_dispatched": ("FD dispatched", "A fire-related call the FD was already dispatched to"),
    "fd_there": ("FD there", "The words said the FD was already there"),
    "fd_late": ("FD late", "Held for the FD, and that incident gone more than 5 min after the call: too late"),
    "shadow": ("shadow", "Counted only: its pack, category or rule is in shadow"),
    "off": ("pushes off", "The kill switch (Settings > Platform > Alerts > Intel: Push) was off"),
    "quiet": ("quiet hours", "In quiet hours (Settings > Platform > Alerts > Intel)"),
    "rate": ("cap", "Over a push cap (an hour, a day, a category an hour): in the digest instead"),
    "merged": ("merged", "An update within the repush limits of an earlier push"),
    "scrub": ("scrubbed", "Withheld by the PII scrub (PII off)"),
    "unconfirmed": ("not confirmed", "A mayday heard once by one speech model, with no second proof: nothing sent"),
    "unsent": ("unsent", "Not taken for sending: no pre-alert topic in effect, the queue full, or not the leader"),
    "late": ("late", "Its transcripts reached intel too late (over the pack's late s after the clip ended, a catch-up "
                     "or an outage): kept as context and at log, never pushed"),
}
POSSIBLE_MAYDAY = "Possible mayday, not confirmed"       # an "unconfirmed" row's name (#1664)
# derived when Event.suppressed is empty (HELD_SQL): label, hover
DERIVED = {
    "mode_pack": ("pack", "Its pack's mode (Settings > Platform > Alerts > Intel) is below push"),
    "mode_category": ("category", "Its category's mode (Settings > Platform > Alerts > Intel) is below push"),
    "mode_rule": ("rules", "Its rules at push mode alone don't reach the threshold (a rule at a lower mode adds to the "
                           "score, never to the level)"),
    "uncorroborated": ("uncorroborated", "The model's alone: no dispatch cue or rule word of its category and no "
                                         "confirmed place in its transmission, so capped at map (Corroborate on)"),
    "model_cap": ("model cap", "The model's: capped below push (its mode, or another call open on the source)"),
    "dismissed": ("dismissed", "Dismissed before it pushed"),
    "expired": ("expired", "Expired before it pushed"),
    "ended": ("ended", "Ended (a disregard) before it pushed"),
    "not_pushed": ("not pushed", "At push, not pushed (yet)"),
    "card_only": ("card only", "A pre-alert shown on the CAD, not pushed"),
}
HELD = {**SUPPRESSED, **DERIVED}
ENGINE_HOLDS = ("unplaced", "out_of_area", "town", "near_incident", "placed_late", "late", "fd_on_scene", "fd_dispatched", "fd_there",
                "fd_late")
POLICY_HOLDS = ("off", "quiet", "rate", "merged", "scrub", "unsent")
HELD_KEY = re.compile(r"[a-z][a-z_]{0,39}")

_IS_MODEL = " OR ".join(f"json_extract(j.value, '$[0]') LIKE '{p}%'" for p in MODEL_PREFIXES)
# The rules list as stored (json.dumps of [[id, rev, weight], ...]: each rule's id right after '["'), read by its text:
# string functions over the row, never json_each per row (a 90-day filtered view, #906 review M2). Python's twin:
# decided_by().
_N_RULES = "((length(e.rules) - length(replace(e.rules, '[\"', ''))) / 2)"
_N_MODEL = ("((length(e.rules) - length(" + "".join("replace(" for _ in MODEL_PREFIXES) + "e.rules"
            + "".join(f", '[\"{p}', '')" for p in MODEL_PREFIXES) + f")) / {len(MODEL_PREFIXES[0]) + 2})")
assert len({len(p) for p in MODEL_PREFIXES}) == 1          # (one length: the count's divisor)
HAS_MODEL = "(" + " OR ".join(f"instr(e.rules, '[\"{p}') > 0" for p in MODEL_PREFIXES) + ")"
HAS_RULE = f"({_N_RULES} > {_N_MODEL})"
# only for a model event at map (the CASE reaches it for those rows alone)
HAS_POS_RULE = f"EXISTS (SELECT 1 FROM json_each(e.rules) j WHERE NOT ({_IS_MODEL}) AND json_extract(j.value, '$[2]') > 0)"
# who raised it: the column save() writes (events.decided_of), else (a row an older release wrote) from its text
DECIDED_SQL = (f"COALESCE(e.decided, CASE WHEN {HAS_MODEL} AND {HAS_RULE} THEN 'both' WHEN {HAS_MODEL} THEN 'model' "
               f"WHEN {HAS_RULE} THEN 'rules' ELSE '' END)")
IS_MODEL_ROW = f"(e.decided IN ('model', 'both') OR (e.decided IS NULL AND {HAS_MODEL}))"
# why it didn't push (the module doc). :packs / :cats: today's pack and category modes, as "pack|mode" and
# "pack|category|mode" (classes()); :corr: Corroborate (backing.py infer_pd_corroborate)
HELD_SQL = f"""CASE
  WHEN e.pushed_at IS NOT NULL THEN ''
  WHEN e.suppressed != '' THEN e.suppressed
  WHEN e.status IN ('dismissed', 'expired', 'ended') THEN e.status
  WHEN e.mode IN ('log', 'map') AND (e.pack || '|' || e.mode) IN (SELECT value FROM json_each(:packs)) THEN 'mode_pack'
  WHEN e.mode IN ('log', 'map') AND (e.pack || '|' || e.category || '|' || e.mode) IN (SELECT value FROM json_each(:cats))
    THEN 'mode_category'
  WHEN e.mode IN ('log', 'map') AND {IS_MODEL_ROW} THEN
    CASE WHEN e.mode = 'map' AND :corr AND e.confirmed = 0 AND NOT {HAS_POS_RULE} THEN 'uncorroborated' ELSE 'model_cap' END
  WHEN e.mode IN ('log', 'map') THEN 'mode_rule'
  WHEN e.mode = 'shadow' THEN 'shadow'
  ELSE 'not_pushed'
END"""
LEVEL_SQL = {"push": "pushed_at IS NOT NULL", "held": "pushed_at IS NULL AND mode = 'push'",     # (on the listing's
             "map": "pushed_at IS NULL AND mode = 'map'", "log": "pushed_at IS NULL AND mode = 'log'",  # own columns)
             "shadow": "pushed_at IS NULL AND mode = 'shadow'"}
COLS = ("id, pack, category, also, source_key, system, first_at, last_at, status, what_score, level, rules, precision, "
        "label_full, town, confirmed, mode, pushed_at, suppressed, near_incident, incident_id, traffic_ids, lat, lon, "
        "radius_m, stated_by, stated_town, answered_by, answered_town, talker_town, handoff, aircraft")
PLACED = "COALESCE(precision, 'none') != 'none' AND lat IS NOT NULL AND lon IS NOT NULL"   # (the listing's columns; row()'s placed)


def console_calls(txs: list[dict], event_tids: set, talker_of, gap_s: float, span_s: float | None = None) -> list[dict]:
    """The calls on a source that are no intel event (the admin's "other calls in the window", #961): its labelled
    dispatch consoles' transmissions (talkers.py: talker_of(row) -> Talker | None) in none of the events, grouped while
    each is within gap_s of the one before, a group never longer than span_s (CALL_SPAN_S), never more than two
    consoles' (one pair talking), never across an event's own row. Left out: an event row's own conversation (_own:
    its console's transmissions just before and after it with only units' between, its answer), and a group none of
    whose transmissions says CALL_WORDS words (a "yeah", a stray "therefore"). An event's own later console traffic
    may show (the lesser error: the hover says "console tx"). txs: [{id, start, system, radio_id, words?}] by air
    time. [{at, n, consoles: [labels]}], oldest first. No labels: none (as before)."""
    span = CALL_SPAN_S if span_s is None else float(span_s)
    tks = [talker_of(t) for t in txs]
    own = _own(txs, tks, event_tids, gap_s)
    groups: list[dict] = []
    g = None
    for i, t in enumerate(txs):
        at, tk = float(t["start"]), tks[i]
        if str(t["id"]) in event_tids:
            g = None
            continue
        if tk is None or not tk.console or i in own:
            continue
        dept = _dept(tk)
        if (g is None or at - g["end"] > gap_s or at - g["at"] > span
                or (dept not in g["depts"] and len(g["depts"]) >= 2)):
            g = {"at": at, "end": at, "n": 0, "consoles": [], "depts": [], "words": 0}
            groups.append(g)
        g["end"], g["n"] = at, g["n"] + 1
        g["words"] = max(g["words"], int(t.get("words", CALL_WORDS) or 0))
        if dept not in g["depts"]:
            g["depts"].append(dept)
        if tk.label not in g["consoles"]:
            g["consoles"].append(tk.label)
    return [{"at": g["at"], "n": g["n"], "consoles": g["consoles"]} for g in groups if g["words"] >= CALL_WORDS]


def _own(txs: list[dict], tks: list, event_tids: set, gap_s: float) -> set[int]:
    """The indexes of the event rows' own console traffic: from each event row, the chain of ADJACENT transmissions
    each within CHAIN_S of the one before it (either way), each the row's department's console or a unit, stopping at
    another department's console or another event's row, and never past CALL_SPAN_S from the row; the consoles in it
    are the row's call-up and follow-up. For a
    unit's row (its report), the chain forward only: its first console is the answer, and that console's department
    the chain's from there. A dispatch after a pause, or across another console, is shown (#961 review: lean to
    showing). gap_s is unused: the chain's step is CHAIN_S."""
    out: set[int] = set()
    for i, t in enumerate(txs):
        if str(t["id"]) not in event_tids:
            continue
        mine = tks[i]
        start = _dept(mine) if mine is not None and mine.console else None
        for step in ((-1, 1) if start else (1,)):
            dept, j, last, at0 = start, i + step, float(t["start"]), float(t["start"])
            while 0 <= j < len(txs) and str(txs[j]["id"]) not in event_tids:
                at = float(txs[j]["start"])
                if abs(at - last) > CHAIN_S or abs(at - at0) > CALL_SPAN_S:
                    break                         # (never past CALL_SPAN_S: units' chatter never hides the next call)
                tk = tks[j]
                if tk is not None and tk.console:
                    if dept is None:
                        dept = _dept(tk)          # a unit's report: the console that answers it
                    elif _dept(tk) != dept:
                        break
                    out.add(j)
                last, j = at, j + step
    return out


def _dept(tk) -> str:
    return " ".join(str(tk.agency or tk.label).lower().split())


def _words(text: str) -> list[str]:
    """What was typed, as lower-case words ("&", "and", "at" dropped: an intersection's)."""
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in ("and", "at")]


def _wordset(text: str) -> set[str]:
    """A label's words, each street type in both forms ("road" and "rd")."""
    out = set()
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        out.add(w)
        ab = STREET_TYPES.get(w)
        if ab:
            out.add(ab)
            if ab in EXPAND:
                out.add(EXPAND[ab])
    return out


def _in_area(words: list[str], label: str) -> bool:
    """Search's area box over an event's place and town: each word whole (a street type in either form), the label
    split as the words are ("I-95 NB", "Main St/Elm St", "O'Neil Ave (rear)")."""
    have = _wordset(label)
    for w in words:
        ab = STREET_TYPES.get(w)
        if not ({w} | ({ab, EXPAND.get(ab, ab)} if ab else set())) & have:
            return False
    return True


def is_model(rule_id) -> bool:
    return str(rule_id).startswith(MODEL_PREFIXES)


def decided_by(rules) -> str:
    """rules | model | both | "" (none): the rules list's model.* / infer.* against the rest (DECIDED_SQL's twin)."""
    return decided_of(rules)


def held_label(key: str, mode: str = "") -> tuple[str, str]:
    """(label, hover) of a held key; a mode key says the mode ("pack log", "category map")."""
    label, tip = HELD.get(key, (key.replace("_", " "), ""))
    if key in ("mode_pack", "mode_category", "mode_rule") and mode:
        label = f"{label} {mode}"
    return label, tip


def _also(raw) -> list:
    """intel_events.also (JSON text): the categories that joined the event (#1759)."""
    try:
        got = json.loads(raw or "[]")
    except ValueError:
        return []
    return got if isinstance(got, list) else []


def _label(pack, r) -> str:
    """The row's words: its category's, then those that joined it (#1759)."""
    from sizeup.intel.push import also_labels, category_label
    lead = category_label(_category(pack, r["category"]), pack.label if pack else "", r["category"])
    return " · ".join([lead, *also_labels(pack, _also(r.get("also")))])


def held_options() -> list[dict]:
    return [{"key": k, "label": v[0], "tip": v[1]} for k, v in HELD.items()]


def _category(pack, name: str) -> dict:
    """A pack's category, 60 Control's alert levels (no pack's category) named."""
    if name == airrows.CATEGORY:
        return {"label": "Alert level"}
    if name in prerows.LABELS:              # (no pack's: the other pre-alerts, prerows.py)
        return {"label": prerows.LABELS[name]}
    return pack.category(name) if pack else {}


def source_names(cad) -> dict[str, str]:
    """{source key: its name}: the radio log's channel per source (comms.sources_seen, once per rev: the Radio page's
    own names). The one place the Intel page names a source."""
    try:
        return {r["source"]: r["channel"] for r in cad.comms.sources_seen() if r.get("source") and r.get("channel")}
    except Exception:  # noqa: BLE001 - a name is never worth the page
        return {}


def source_name(names: dict, key: str) -> str:
    """A source's name: the resolver's (source_names), else the key's own words ("mrrs 9211", "FG1")."""
    if not key:
        return ""
    if names.get(key):
        return names[key]
    parts = key.split(":")
    if parts[0] == "p25" and len(parts) == 3:
        return f"{parts[1]} {parts[2]}"
    if parts[0] == "tg" and len(parts) == 2:
        return f"TG {parts[1]}"
    return parts[-1]


def _when(v: str, end: bool) -> float | None:
    v = (v or "").strip()[:40]
    if not v:
        return None
    try:
        f = float(v)
    except ValueError:
        f = None
    if f is not None:
        if not math.isfinite(f):
            raise CadError("from, to: a date (2026-11-01) or unix seconds")
        return f
    try:
        d = datetime.fromisoformat(v)
    except ValueError:
        raise CadError("from, to: a date (2026-11-01) or unix seconds") from None
    if end and len(v) <= 10:           # a day: to its end, the next local midnight (a DST day is 23 or 25 h)
        d = datetime.combine(d.date() + timedelta(days=1), datetime.min.time())
    if d.tzinfo is None:
        d = d.replace(tzinfo=TZ)
    return d.timestamp()


class IntelLog:
    """The Intel page's list (the module doc): one read per page, nothing written here."""

    def __init__(self, cad, engine):
        self.cad, self.engine = cad, engine
        self._facets: tuple | None = None          # (key, facets): the range's choices, again only on a new revision
        self._totals: dict = {}                     # filters -> (revision, total): a poll's count, again only then
        self._olders: dict = {}                     # (filters, revision, range bucket) -> (older, more)
        self._twin_memo: tuple | None = None        # (key, airrows.twins)
        self._air_seen, self._air_moves = None, 0   # the pre-alerts' revision as last listed, and its changes

    def _rev(self) -> int:
        """The events' revision for what the list shows (events.py list_rev: an event saved, dismissed, voted on or
        delivered; never a rule hit)."""
        return int(getattr(self.engine.events, "list_rev", getattr(self.engine.events, "rev", 0)))

    # -- today's settings, as HELD_SQL reads them ----------------------------------------------------------------------

    def classes(self) -> dict:
        """{packs, cats, corr}: the pack and category modes below push (HELD_SQL's :packs / :cats) and Corroborate."""
        packs, cats = [], []
        for p in getattr(self.engine, "packs", []) or []:
            for m in ("log", "map"):
                if p.mode == m:
                    packs.append(f"{p.name}|{m}")
                for c, d in p.categories.items():
                    if d.get("mode") == m and p.mode != m:
                        cats.append(f"{p.name}|{c}|{m}")
        corr = True
        b = getattr(self.engine, "backing", None)
        if b is not None:
            try:
                corr = bool(b.cfg().get("infer_pd_corroborate", True))
            except Exception:  # noqa: BLE001 - its default
                corr = True
        return {"packs": json.dumps(packs), "cats": json.dumps(cats), "corr": int(corr)}

    def would(self, r: dict, key: str, decided: str) -> str:
        """The level it would have had if not held (the module doc); "" when the same or not known."""
        if r["pushed_at"] is not None:
            return ""
        p = self.engine.pack(r["pack"]) if hasattr(self.engine, "pack") else None
        if key in POLICY_HOLDS:
            return "push"
        if key in ("mode_pack", "mode_category"):          # held by a mode: its rules' own rung is push (#906 review)
            return "push" if mode_rank(r["mode"]) < mode_rank("push") else ""
        if p is None:
            return ""
        cap = lowest(p.mode, p.category(r["category"]).get("mode", "push"))
        if key in ("uncorroborated", "model_cap"):
            out = cap
        elif key in ENGINE_HOLDS:
            if decided == "model":
                out = cap
            else:
                from sizeup.intel.model import Event
                try:
                    out = self.engine._event_mode(p, Event(pack=r["pack"], category=r["category"], rules=r["rules"]))
                except Exception:  # noqa: BLE001 - not known
                    return ""
        else:
            return ""
        return out if mode_rank(out) > mode_rank(r["mode"]) else ""

    # -- the page ------------------------------------------------------------------------------------------------------

    def query(self, q: dict, air: bool = False) -> dict:
        """The filters of a query string as SQL: {inner, outer, args, since, until, page, size} (list(), ids()). air:
        the airport pre-alerts in the same table (airrows.py; the page's list and map, never the export)."""
        def one(k: str, n: int = 80) -> str:
            return str((q.get(k) or [""])[0] or "").strip()[:n]

        def many(k: str, allowed) -> list[str]:
            vals = [x for x in one(k, 200).split(",") if x]
            bad = [x for x in vals if x not in allowed]
            if bad:
                raise CadError(f"{k}: {' | '.join(allowed)}")
            return vals
        from sizeup.intel.notes import REVIEW_TAGS, TAGS
        now = self.cad.clock()
        review = one("review", 4) in ("1", "true", "yes")
        # by the notes (their words, a tag): every event kept, a noted one up to a year (#913 review F2)
        noted = review or bool(one("q", 200)) or bool(one("tag", 200))
        span = NOTES_SPAN_S if noted else SPAN_MAX_S
        until = _when(one("to", 40), True)
        since = _when(one("from", 40), False)
        until = now + 60 if until is None else until
        rng = one("range", 8) or "24h"
        if rng not in RANGES:
            raise CadError(f"range: {' | '.join(RANGES)}")
        applied = "" if since is not None or noted or one("to") else rng
        if since is None:
            since = until - (span if noted else RANGES[rng]) if one("to") or noted else now - RANGES[rng]
        if until <= since:
            raise CadError("to: after from")
        if until - since > span:
            since = until - span
        try:
            page = max(0, int(one("page", 6) or 0))
            size = min(PAGE_MAX, max(1, int(one("size", 4) or PAGE_SIZE)))
            upto = int(one("upto", 20)) if one("upto", 20) else None
        except ValueError:
            raise CadError("page, size, upto: numbers") from None
        if upto is not None and not 0 <= upto < 2 ** 63:
            raise CadError("upto: an event id")
        levels, statuses = many("level", LEVELS), many("status", STATUSES)
        decided = many("decided", DECIDED)
        tags = many("tag", TAGS)
        held = [x for x in one("held", 200).split(",") if x]
        if any(not HELD_KEY.fullmatch(x) for x in held):       # (a value this page doesn't name yet still filters)
            raise CadError(f"held: {' | '.join(HELD)}")
        args = {"since": since, "until": until, **self.classes()}
        where = []
        if levels:
            where.append("(" + " OR ".join(LEVEL_SQL[x] for x in levels) + ")")
        if statuses:
            where.append(f"status IN ({', '.join(':st%d' % i for i in range(len(statuses)))})")
            args.update({f"st{i}": s for i, s in enumerate(statuses)})
        for k, col in (("category", "category"), ("pack", "pack"), ("source", "source_key"), ("system", "system")):
            v = one(k, 120)
            if v and k == "category":                   # the lead's or a joined one's (#1759)
                where.append("(category = :category OR instr(also, :also_q) > 0)")
                args.update(category=v, also_q=json.dumps(v))
            elif v:
                where.append(f"{col} = :{k}")
                args[k] = v
        if decided:
            where.append(f"decided IN ({', '.join(':dc%d' % i for i in range(len(decided)))})")
            args.update({f"dc{i}": s for i, s in enumerate(decided)})
        if held:
            where.append(f"held IN ({', '.join(':hd%d' % i for i in range(len(held)))})")
            args.update({f"hd{i}": s for i, s in enumerate(held)})
        text = one("q", 200)
        if text:                       # the notes' words (sizeup/intel/notes.py), each word anywhere in a note
            for i, w in enumerate(text.split()[:8]):
                where.append(f"id IN (SELECT event_id FROM intel_notes WHERE text LIKE :nq{i} ESCAPE '\\')")
                args[f"nq{i}"] = "%" + re.sub(r"([\\%_])", r"\\\1", w) + "%"
        if tags:
            where.append("id IN (SELECT n.event_id FROM intel_notes n, json_each(n.tags) t WHERE t.value IN "
                         f"({', '.join(':tg%d' % i for i in range(len(tags)))}))")
            args.update({f"tg{i}": s for i, s in enumerate(tags)})
        if review:                     # tagged for a rule or model change and not acted on yet: by the NOTE's time (its
            # last change in the range), never the event's, so an item never drops out while it is kept (F3)
            where.append("id IN (SELECT n.event_id FROM intel_notes n, json_each(n.tags) t WHERE n.done = '' AND "
                         "n.updated_at >= :since AND n.updated_at < :until AND t.value IN "
                         f"({', '.join(':rv%d' % i for i in range(len(REVIEW_TAGS)))}))")
            args.update({f"rv{i}": s for i, s in enumerate(REVIEW_TAGS)})
        head = (f"SELECT {', '.join('e.' + c.strip() for c in COLS.split(','))}, {HELD_SQL} AS held, "
                f"{DECIDED_SQL} AS decided FROM intel_events e WHERE ")
        snap = ""
        if upto is not None:
            snap = " AND e.id <= :upto"
            args["upto"] = upto
        # the airport pre-alerts, listed beside the events (never a UNION: the events keep their index's order) and one row
        # with their twin: a row is left out only while the one standing for it passes the same filters (_fold)
        outer = " AND ".join(where) or "1"
        twins = self._twins(until - span) if air and self._air_rev() is not None else None
        pre = prerows.rev(self.cad.store) if air else None
        base = head
        upto_air = upto_pre = None
        if pre is not None:
            m = re.fullmatch(r"(\d{1,18})\.(\d{1,18})", one("upto_pre", 40))
            upto_pre = one("upto_pre", 40) if m else None
            args.update(upto_ph=int(m.group(1)) if m else 2 ** 62, upto_in=int(m.group(2)) if m else 2 ** 62)
        if twins is not None:
            upto_air = one("upto_air", 18)
            upto_air = int(upto_air) if upto_air.isdigit() else None
            args["upto_air"] = 2 ** 62 if upto_air is None else upto_air
        when_e = "1" if review else "e.first_at >= :since AND e.first_at < :until"
        when_a = "1" if review else "a.at >= :since AND a.at < :until"
        older = older_air = None
        # the filters' events kept before since (what a longer range adds): none for the review queue (every date)
        wider = not review and since > until - span
        if wider:
            args["floor"] = until - span
        alerts = None
        if twins is not None:
            hide_e, hide_a = self._fold(twins, base, snap, when_e, when_a, outer, args)
            args.update(hide_e=json.dumps(hide_e), hide_a=json.dumps(hide_a))
            head = head.replace(" WHERE ", " WHERE e.id NOT IN (SELECT value FROM json_each(:hide_e)) AND ")
        alerts = self._beside(f"{when_a} AND a.id NOT IN (SELECT value FROM json_each(:hide_a))"
                              if twins is not None else None, when_a, pre)
        inner = head + when_e + snap
        if wider:
            older = head + "e.first_at >= :floor AND e.first_at < :since" + snap
            if twins is not None:          # (folded as the longer list would: the other half anywhere in it)
                hide_e, hide_a = self._fold(twins, base, snap, "e.first_at >= :floor AND e.first_at < :until",
                                            "a.at >= :floor AND a.at < :until", outer, args)
                # ... and a half whose twin is in this list already adds no row
                cur_e, cur_a = self._fold([(a, e, not own) for a, e, own in twins], base, snap, when_e, when_a, outer, args)
                args.update(hide_e_old=json.dumps(hide_e + cur_e), hide_a_old=json.dumps(hide_a + cur_a))
                older = older.replace(":hide_e)", ":hide_e_old)")
            older_air = self._beside("a.at >= :floor AND a.at < :since AND a.id NOT IN (SELECT value FROM "
                                     "json_each(:hide_a_old))" if twins is not None else None,
                                     "a.at >= :floor AND a.at < :since", pre)
        return {"inner": inner, "alerts": alerts, "outer": outer, "args": args, "since": since, "until": until,
                "page": page, "size": size, "now": now, "range": applied, "older": older, "older_air": older_air,
                "upto": upto, "twins": twins or [], "air": twins is not None, "upto_air": upto_air,
                "pre": pre, "upto_pre": upto_pre}

    @staticmethod
    def _alerts(where: str) -> str:
        return airrows.select(COLS, f"{where} AND a.id <= :upto_air")

    def _beside(self, air_where: str | None, pre_where: str, pre: dict | None) -> str | None:
        """The rows listed beside the events: the airport pre-alerts (air_where) and the other pre-alerts (prerows.py;
        pre: prerows.rev) as one SELECT; None: neither."""
        parts = [] if air_where is None else [self._alerts(air_where)]
        if pre is not None:
            parts += prerows.selects(COLS, pre_where, pre["tables"], upto=True)
        return " UNION ALL ".join(f"SELECT * FROM ({p})" for p in parts) or None

    def _fold(self, twins: list, head: str, snap: str, when_e: str, when_a: str, outer: str, args: dict) -> tuple:
        """(event ids, pre-alert ids) left out of a list: a twin's half whose other half is in it (its time and filters)."""
        stand_a = [a for a, _e, own in twins if own]
        stand_e = [e for _a, e, own in twins if not own]
        args = {**args, "stand_a": json.dumps(stand_a), "stand_e": json.dumps(stand_e)}
        got_a = got_e = set()
        if stand_a:
            sql = self._alerts(f"{when_a} AND a.id IN (SELECT value FROM json_each(:stand_a))")
            got_a = {-r["id"] for r in self.cad.store.q(f"SELECT id FROM ({sql}) WHERE {outer}", args)}
        if stand_e:
            sql = f"{head}{when_e}{snap} AND e.id IN (SELECT value FROM json_each(:stand_e))"
            got_e = {r["id"] for r in self.cad.store.q(f"SELECT id FROM ({sql}) WHERE {outer}", args)}
        return ([e for a, e, own in twins if own and a in got_a],
                [a for a, e, own in twins if not own and e in got_e])

    def _folded_choices(self, twins: list, hide_e: list, hide_a: list, args: dict) -> list[dict]:
        """A folded half's category, source and system where its standing twin's differ: a filter on one of them lists
        it (the standing one doesn't pass), so it is a choice, counted."""
        pairs = [(e, -a, own) for a, e, own in twins if (e in hide_e if own else a in hide_a)]
        if not pairs:
            return []
        ids = {"te": json.dumps([p[0] for p in pairs]), "ta": json.dumps([-p[1] for p in pairs]),
               "upto_air": args["upto_air"]}
        half = {r["id"]: r for r in self._rq("SELECT id, category, source_key, system FROM intel_events WHERE id IN "
                                             "(SELECT value FROM json_each(:te))", ids)}
        alerts = self._alerts("a.id IN (SELECT value FROM json_each(:ta))")
        half.update({r["id"]: r for r in self._rq(f"SELECT id, category, source_key, system FROM ({alerts})", ids)})
        out = []
        for e, a, own in pairs:
            gone, kept = (half.get(e), half.get(a)) if own else (half.get(a), half.get(e))
            if gone is not None and kept is not None:
                out.append({**{k: gone[k] if gone[k] != kept[k] else "" for k in ("category", "source_key", "system")},
                            "n": 1})
        return out

    # -- the airport pre-alerts (airrows.py): never in the way of the events --------------------------------------------

    def _air_rev(self) -> tuple | None:
        """What changes when a pre-alert does (raised, moved, pushed, ended, joined to an event): sums over its few
        rows. None: none kept (or none readable): the events alone, as before."""
        try:
            r = self.cad.store.one("SELECT TOTAL(1) AS n, MAX(rowid) AS i, TOTAL(updated_at) AS u, TOTAL(outcome_at) AS o, "
                                   "TOTAL(incident_id) AS e, TOTAL(LENGTH(data)) AS d, TOTAL(LENGTH(status)) AS s "
                                   "FROM airport_alerts")
        except sqlite3.Error:
            return None
        if not r["n"]:
            return None
        return (r["n"], r["i"] or 0, r["u"], r["o"], r["e"], r["d"], r["s"])

    def _twins(self, floor: float) -> list | None:
        """airrows.twins, read again only when an event or a pre-alert changed (the floor by the hour)."""
        floor = floor // 3600 * 3600
        key = (self._rev(), self._air_rev(), floor)
        if self._twin_memo is not None and self._twin_memo[0] == key:
            return self._twin_memo[1]
        try:
            out = airrows.twins(self.cad.store.q, floor)
        except sqlite3.Error as e:
            self.cad.log(f"CAD: Intel page: airport pre-alerts not read ({type(e).__name__})")
            return None
        self._twin_memo = (key, out)
        return out

    def _air_rows(self, sql: str | None, f: dict, cols: str = "*") -> list:
        """The filtered pre-alert rows (all of them: a few), newest first; none when they can't be read."""
        if sql is None:
            return []
        try:
            return self.cad.store.q(f"SELECT {cols} FROM ({sql}) WHERE {f['outer']} ORDER BY first_at DESC, id DESC",
                                    f["args"])
        except sqlite3.Error as e:
            self.cad.log(f"CAD: Intel page: airport pre-alerts not read ({type(e).__name__})")
            return []

    def _page_rows(self, f: dict, air: list) -> list:
        """A page of events and pre-alerts together, newest first."""
        off, size = f["page"] * f["size"], f["size"]
        sql = f"SELECT * FROM ({f['inner']}) WHERE {f['outer']} ORDER BY first_at DESC, id DESC LIMIT :lim OFFSET :off"
        if not air:
            return self.cad.store.q(sql, {**f["args"], "lim": size, "off": off})
        start = max(0, off - len(air))          # the events that can be on the page, however the pre-alerts fall
        events = self.cad.store.q(sql, {**f["args"], "lim": size + len(air), "off": start})
        newest = lambda r: (r["first_at"], r["id"])         # noqa: E731
        ahead = sum(newest(a) > newest(events[0]) for a in air) if start and events else 0
        if start and not events:
            return []
        rows = sorted([*events, *air[ahead:]], key=newest, reverse=True)
        return rows[off - start - ahead:][:size]

    def list(self, q: dict, operator: str = "") -> dict:
        store = self.cad.store
        air_rev = self._air_rev()
        pre = prerows.rev(store)
        rev = (self._rev(), air_rev, pre and pre["sig"])
        # the snapshot first: the newest id now, before any count or row (an event saved after it: on no page yet,
        # and not in this answer's total, older or rows either)
        fkey = json.dumps([sorted((k, v) for k, v in q.items() if k not in ("page", "poll")), self.classes()])
        if air_rev is not None and not str((q.get("upto_air") or [""])[0] or "").strip():
            q = {**q, "upto_air": [str(air_rev[1])]}
        if pre is not None and not str((q.get("upto_pre") or [""])[0] or "").strip():
            q = {**q, "upto_pre": [f"{pre['max'].get('prealerts', 0)}.{pre['max'].get('incoming', 0)}"]}
        if not str((q.get("upto") or [""])[0] or "").strip():
            q = {**q, "upto": [str(int(store.one("SELECT COALESCE(MAX(id), 0) AS n FROM intel_events", {})["n"]))]}
        f = self.query(q, air=True)
        inner, outer, args, page, size, upto = f["inner"], f["outer"], f["args"], f["page"], f["size"], f["upto"]
        air = self._air_rows(f["alerts"], f)
        # a poll (the page's own, ?poll=1) counts again only when the events changed: the same filters, the same total
        hit = self._totals.get(fkey)
        if str((q.get("poll") or [""])[0]) == "1" and hit is not None and hit[0] == rev:
            total = hit[1]
        else:
            total = store.one(f"SELECT COUNT(*) AS n FROM ({inner}) WHERE {outer}", args)["n"] + len(air)
            if len(self._totals) > 64:
                self._totals.clear()
            self._totals[fkey] = (rev, total)
        older, older_more = self._older(f, fkey, rev, total) if f["older"] else (0, False)
        rows = self._page_rows(f, air)
        names = source_names(self.cad)
        ids = [r["id"] for r in rows]
        # a pre-alert's row votes and carries notes through its twin event, when it has one
        twin: dict[int, int] = {}
        for a, e, own in f["twins"]:
            if own:
                twin.setdefault(-a, e)
        vid = {i: twin.get(i, i) for i in ids}
        votes, mine = self._votes([v for v in vid.values() if v > 0], operator)
        notes = self._notes([v for v in vid.values() if v > 0])
        nb = self.neighbours([r for r in rows if r["id"] > 0])
        extra = self._air_extra([-i for i in ids if i < 0 and not prerows.split(i)], twin)
        names = {**names, "adsb": "ADS-B", **prerows.SOURCES}
        out = []
        for r in rows:
            v = vid[r["id"]]
            row = {**self.row(r, names, votes.get(v, {}), mine.get(v, [])),
                   "notes": notes.get(v, {"n": 0, "tags": [], "review": 0}), **nb.get(r["id"], {"siblings": [], "calls": []})}
            if prerows.split(r["id"]):
                row.update(self._pre_extra(r["id"]))
            elif r["id"] < 0:
                row.pop("aircraft_unid", None)          # (only an alert level's has candidates to pick from: below)
                row.update(extra.get(-r["id"]) or {"kind": "airport", "pid": -r["id"], "intel_id": None})
            out.append(row)
        from sizeup.intel.notes import REVIEW_TAGS, TAGS
        return {"events": out, "total": total, "page": page, "size": size, "since": f["since"], "until": f["until"],
                "now": f["now"], "range": f["range"], "older": older, "older_more": older_more, "upto": upto,
                **({"upto_air": f["upto_air"]} if f["air"] else {}),
                **({"upto_pre": f["upto_pre"]} if f["pre"] else {}),
                "facets": self.facets(f["since"], f["until"], names, f), "held": held_options(),
                "levels": list(LEVELS), "decided": list(DECIDED), "statuses": list(STATUSES), "tags": list(TAGS),
                "review_tags": list(REVIEW_TAGS), "map_rev": self._map_rev((air_rev, pre and pre["sig"]) if air_rev or pre else None, rev)}

    def _map_rev(self, air_rev, rev) -> int:
        """The events' map revision, moved on too whenever a pre-alert changes (it only ever grows)."""
        if air_rev != self._air_seen:
            self._air_seen = air_rev
            self._air_moves += 1
        return int(getattr(self.engine.events, "map_rev", 0) or 0) + self._air_moves

    def _pre_extra(self, rid: int) -> dict:
        """Another pre-alert row's own fields (prerows.extra); what its id says, without them."""
        kind, pid = prerows.split(rid)
        try:
            return prerows.extra(self.cad, rid) or {"kind": kind, "pid": pid, "intel_id": None}
        except Exception as e:  # noqa: BLE001 - the row without them
            self.cad.log(f"CAD: Intel page: pre-alerts' details ({type(e).__name__})")
            return {"kind": kind, "pid": pid, "intel_id": None}

    def _air_extra(self, pids: list[int], twin: dict) -> dict[int, dict]:
        """A pre-alert row's own fields: kind, pid, intel_id (its twin event), label, how it ended (fixed words; the
        note in the hover, as the CAD's card shows it), its event, and its aircraft in intel's fields."""
        try:
            from sizeup import context_bundle
            from sizeup.intel.airport import shown as aircraft_shown
            out = {}
            finder, followed = getattr(self.cad, "alert_aircraft", None), None
            for pid, a in airrows.rows(self.cad.store.q, pids).items():
                level = (a["data"].get("alert_level") or {}).get("level")
                end = context_bundle.ended(a)
                air = aircraft_shown({"aircraft": airrows.aircraft_of(a)})
                air.pop("aircraft_unid", None)
                x = {"kind": "airport", "pid": pid, "intel_id": twin.get(-pid), "n": len(a["data"].get("snippets") or []),
                     "title": a["title"], **air,
                     "event": {"id": a["incident_id"], "number": a["incident_number"] or f"#{a['incident_id']}"}
                     if a["incident_id"] else None,
                     "ended": {**end, "note": a["note"] or ""} if end else None}
                if level:
                    x["label"] = f"Airport alert {int(level)}"
                    if finder is not None:      # its aircraft as followed (#1463): words, never an old position
                        followed = finder.followed() if followed is None else followed
                        x.update(finder.row(a, followed, self.cad.clock()))
                out[pid] = x
            return out
        except Exception as e:  # noqa: BLE001 - the row without them
            self.cad.log(f"CAD: Intel page: airport pre-alerts' details ({type(e).__name__})")
            return {}

    def _older(self, f: dict, fkey: str, rev: int, total: int) -> tuple[int | None, bool]:
        """(older, more): the filters' events kept before the range, for the last page only (where the page shows it:
        (None, False) on another), at most OLDER_MAX (a LIMIT under the COUNT: never the whole 90 days counted).
        Kept per filters until the events change or the range moves FACET_S."""
        if (f["page"] + 1) * f["size"] < total:
            return None, False
        key = (fkey, rev, int(f["since"] // FACET_S))
        hit = self._olders.get(key)
        if hit is None:
            n = self.cad.store.one(f"SELECT COUNT(*) AS n FROM (SELECT 1 FROM ({f['older']}) WHERE {f['outer']} "
                                   f"LIMIT {OLDER_MAX + 1})", f["args"])["n"] + len(self._air_rows(f["older_air"], f, "id"))
            hit = (min(n, OLDER_MAX), n > OLDER_MAX)
            if len(self._olders) > 64:
                self._olders.clear()
            self._olders[key] = hit
        return hit

    def map(self, q: dict) -> dict:
        """GET /api/cad/intel/list?map=1 (the module doc): the filters' placed events as pins, all pages, the newest
        MAP_MAX; the placed and unplaced counted. Two reads on intel_events_first, the same filters as list()."""
        f = self.query(q, air=True)
        inner, outer, args = f["inner"], f["outer"], f["args"]
        store = self.cad.store
        air = self._air_rows(f["alerts"], f)
        n = store.one(f"SELECT COALESCE(SUM(CASE WHEN {PLACED} THEN 1 ELSE 0 END), 0) AS placed, "
                      f"COALESCE(SUM(CASE WHEN {PLACED} THEN 0 ELSE 1 END), 0) AS unplaced FROM ({inner}) WHERE {outer}",
                      args)
        cols = ("id, pack, category, also, lat, lon, precision, radius_m, confirmed, mode, pushed_at, held, first_at, "
                "(aircraft LIKE '%\"hex\": \"%') AS air")
        rows = store.q(f"SELECT {cols} FROM ({inner}) WHERE ({outer}) AND {PLACED} ORDER BY first_at DESC, id DESC LIMIT :lim",
                       {**args, "lim": MAP_MAX})
        if air:                                         # the pre-alerts' pins among them
            pins_air = store.q(f"SELECT {cols} FROM ({f['alerts']}) WHERE ({outer}) AND {PLACED}", args)
            rows = sorted([*rows, *pins_air], key=lambda r: (r["first_at"], r["id"]), reverse=True)[:MAP_MAX]
            n = {"placed": n["placed"] + len(pins_air), "unplaced": n["unplaced"] + len(air) - len(pins_air)}
        labels: dict = {}
        pins = []
        for r in rows:
            lk = (r["pack"], r["category"], r.get("also"))
            if lk not in labels:
                p = self.engine.pack(r["pack"]) if hasattr(self.engine, "pack") else None
                labels[lk] = _label(p, r)
            pushed = r["pushed_at"] is not None
            pins.append({"id": r["id"], "lat": round(r["lat"], 6), "lon": round(r["lon"], 6), "precision": r["precision"],
                         "radius_m": round(r["radius_m"] or 0), "confirmed": bool(r["confirmed"]),
                         "level": "push" if pushed else "held" if r["mode"] == "push" else r["mode"],
                         "category": r["category"], "label": labels[lk],
                         "held": "" if pushed else held_label(r["held"] or "", r["mode"])[0],
                         # an airport event with an aircraft on ADS-B: its trail when selected (airtrail.py)
                         **({"air": True} if r["air"] else {})})
        fixed: dict = {}                                # the latest picked place of each (updated_at order)
        # (a folded event's picked place shows as its pre-alert's)
        hidden = set(json.loads(args.get("hide_e", "[]")))
        shown_as = {e: -a for a, e, own in f["twins"] if own and e in hidden}
        for r in store.q(f"SELECT event_id, corrected_lat, corrected_lon, corrected_label, corrected_precision FROM "
                         f"intel_notes WHERE corrected_lat IS NOT NULL AND corrected_lon IS NOT NULL AND (event_id IN "
                         f"(SELECT id FROM ({inner}) WHERE {outer}) OR event_id IN (SELECT value FROM json_each(:folded))) "
                         "ORDER BY updated_at, id", {**args, "folded": json.dumps(list(shown_as))}):
            rid = shown_as.get(r["event_id"], r["event_id"])
            fixed[rid] = {"id": rid, "lat": round(r["corrected_lat"], 6),
                                    "lon": round(r["corrected_lon"], 6), "label": r["corrected_label"],
                                    "precision": r["corrected_precision"]}
        corrected = sorted(fixed.values(), key=lambda c: -c["id"])[:MAP_MAX]
        return {"pins": pins, "placed": n["placed"], "unplaced": n["unplaced"], "limit": MAP_MAX, "since": f["since"],
                "until": f["until"], "corrected": corrected}

    # -- Search's Intel events (#937) ---------------------------------------------------------------------------------

    def search(self, q: dict) -> dict:
        """GET /api/cad/intel/search (the module doc): Search's time, area and words over the events kept."""
        def one(k: str, n: int) -> str:
            return str((q.get(k) or [""])[0] or "").strip()[:n]
        now = self.cad.clock()
        until = _when(one("to", 40), True)
        since = _when(one("from", 40), False)
        until = now + 60 if until is None else until
        if since is None or until - since > SPAN_MAX_S:
            since = until - SPAN_MAX_S
        if until <= since:
            raise CadError("to: after from")
        # the range's newest SEARCH_SCAN events, off the store's lock (the calls search's own read-only connection); the
        # area and the words over them here: never a scan of the whole range
        rows = self._rq(
            "SELECT e.id, e.pack, e.category, e.also, e.first_at, e.status, e.mode, e.pushed_at, e.precision, e.lat, e.lon, "
            "e.radius_m, e.confirmed, e.label_full, e.town, e.talker_town, e.handoff, e.traffic_ids FROM intel_events e "
            "WHERE e.first_at >= :since AND e.first_at < :until ORDER BY e.first_at DESC, e.id DESC LIMIT :scan",
            {"since": since, "until": until, "scan": SEARCH_SCAN + 1})
        rows, alerts, twins = self._search_air(rows, since, until)
        capped = len(rows) > SEARCH_SCAN
        rows = rows[:SEARCH_SCAN]
        scanned = len(rows)
        area = _words(one("where", 120))[:SEARCH_WORDS]
        if area:
            rows = [r for r in rows if r["precision"] not in (None, "none") and _in_area(area, f"{r['label_full']} {r['town']}")]
        packs = {p.name: p for p in getattr(self.engine, "packs", []) or []}
        labels: dict = {}
        for r in rows:
            k = (r["pack"], r["category"], r.get("also"))
            if k not in labels:
                labels[k] = _label(packs.get(r["pack"]), r)
        matched: dict[int, set] = {}
        words = _words(one("text", 200))[:SEARCH_WORDS]
        more = False
        if words:
            # newest first, a chunk at a time: the label and the place first, the transcripts only for the words they
            # left open, and no further once past SEARCH_MAX (the total then a floor: "more")
            keep = []
            for i in range(0, len(rows), WORD_CHUNK):
                chunk = rows[i:i + WORD_CHUNK]
                open_: dict[int, set] = {}
                for r in chunk:
                    codes = " ".join((r["category"], *_also(r.get("also")))).replace("_", " ")
                    cat = _wordset(f"{labels[(r['pack'], r['category'], r.get('also'))]} {codes}")
                    place = _wordset(f"{r['label_full']} {r['town']}") if r["precision"] != "none" else set()
                    m = matched[r["id"]] = set()
                    left = set()
                    for w in words:
                        c, pl = any(x.startswith(w) for x in cat), any(x.startswith(w) for x in place)
                        if c:
                            m.add("category")
                        if pl:
                            m.add("place")
                        if not (c or pl):
                            left.add(w)
                    open_[r["id"]] = left
                need = [r for r in chunk if open_[r["id"]]]
                heard = self._heard(need, sorted(set().union(*open_.values()))) if need else {}
                for r in chunk:
                    left = open_[r["id"]]
                    if all(r["id"] in heard.get(w, ()) for w in left):
                        if left:
                            matched[r["id"]].add("radio")
                        keep.append(r)
                if len(keep) > SEARCH_MAX:
                    more = i + WORD_CHUNK < len(rows)
                    break
            rows = keep
        ids = {r["id"] for r in rows}             # a twin's other half among the matches: one row
        folded = {e if own else -a for a, e, own in twins if (-a if own else e) in ids}
        rows = [r for r in rows if r["id"] not in folded]
        out = []
        page = rows[:SEARCH_MAX]
        helds = {}
        if page:                                   # why each didn't push: for the rows returned only
            helds = {h["id"]: h["held"] for h in self._rq(
                f"SELECT e.id, {HELD_SQL} AS held FROM intel_events e WHERE e.id IN (SELECT value FROM json_each(:ids))",
                {**self.classes(), "ids": json.dumps([r["id"] for r in page])})}
            helds.update({r["id"]: r["held"] for r in page if r["id"] in alerts})
        presses = prerows.pages(self.cad, [r["id"] for r in page])
        for r in page:
            p = packs.get(r["pack"])
            pushed = r["pushed_at"] is not None
            held = None
            if not pushed:
                key = helds.get(r["id"]) or ""
                label, tip = held_label(key, r["mode"])
                held = {"key": key, "label": label, "tip": tip}
            placed = r["precision"] != "none" and r["lat"] is not None and r["lon"] is not None
            press = {"page": presses[r["id"]]} if r["id"] in presses else {}
            out.append({**press, "id": r["id"], "at": r["first_at"], "status": r["status"], "category": r["category"],
                        "label": POSSIBLE_MAYDAY if held and held["key"] == "unconfirmed" else
                        labels[(r["pack"], r["category"], r.get("also"))],
                        "pack_label": p.label if p else prerows.PACK_LABEL if r["pack"] == prerows.PACK else r["pack"],
                        "level": "push" if pushed else "held" if r["mode"] == "push" else r["mode"], "held": held,
                        "place": r["label_full"] if r["precision"] != "none" else "", "precision": r["precision"],
                        "confirmed": bool(r["confirmed"]), "town": r["town"],
                        "lat": round(r["lat"], 6) if placed else None, "lon": round(r["lon"], 6) if placed else None,
                        "radius_m": round(r["radius_m"] or 0), "matched": sorted(matched.get(r["id"], ())),
                        # no place heard: "<Town> (handoff)" / "(talker)" (model.py shown_place), never "unplaced"
                        **shown_place(r)})
        return {"events": out, "total": len(rows), "more": more, "limit": SEARCH_MAX,
                "scanned": scanned, "capped": capped, "since": since,
                "until": until}

    def _search_air(self, rows: list, since: float, until: float) -> tuple[list, set, list]:
        """Search's events with the pre-alerts among them (airrows.py, prerows.py), newest first, the pre-alerts' ids and
        the airport's twins (folded once the words have matched); the events alone when none can be read."""
        where = "a.at >= :since AND a.at < :until"
        args = {"since": since, "until": until, "scan": SEARCH_SCAN + 1}
        twins = self._twins(since) if self._air_rev() is not None else None
        pre = prerows.rev(self.cad.store)
        reads = [] if twins is None else [airrows.select(COLS, where)]
        reads += prerows.selects(COLS, where, pre["tables"]) if pre else []
        more: list = []
        for sql in reads:
            try:
                more += self._rq(f"{sql} ORDER BY a.at DESC LIMIT :scan", args)
            except sqlite3.Error as e:
                self.cad.log(f"CAD: Intel search: pre-alerts not read ({type(e).__name__})")
        if not more:
            return rows, set(), []
        got = sorted([*rows, *more], key=lambda r: (r["first_at"], r["id"]), reverse=True)
        return got[:SEARCH_SCAN + 1], {r["id"] for r in more}, twins or []

    # -- the other calls in an event's window ------------------------------------------------------------------------

    def span(self, pack: str = "") -> float:
        """An event's window for its other calls: More info's Timeline's (±SIBLING_S, context_bundle WINDOW_S)."""
        return SIBLING_S

    def neighbours(self, rows: list[dict]) -> dict[int, dict]:
        """{event id: {siblings: [{id, at, category, label}], calls: [{at, n, consoles}], truncated?}} for these rows
        (the module doc): per source, the rows' windows merged into spans, then one read of its events and one of its
        transmissions (no text: a word count) per span, on Search's read-only connection (_rq: never the store's
        lock); split per row here."""
        from sizeup.intel.push import category_label
        out: dict[int, dict] = {r["id"]: {"siblings": [], "calls": []} for r in rows}
        groups: dict[str, list[dict]] = {}
        for r in rows:
            if r.get("source_key"):
                groups.setdefault(r["source_key"], []).append(r)
        labels: dict = {}
        talker_of = getattr(getattr(self.engine, "talkers", None), "of", None)
        for key, rs in groups.items():
            gap = max(self._gap(r["pack"]) for r in rs)
            spans: list[list[float]] = []
            for lo, hi in sorted((float(r["first_at"]) - SIBLING_S - gap, float(r["last_at"]) + SIBLING_S + gap)
                                 for r in rs):
                if spans and lo <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], hi)
                else:
                    spans.append([lo, hi])
            evs: dict = {}
            txs: dict = {}
            truncated: list = []
            for lo, hi in spans:
                # every event overlapping it, however long (a two-hour barricade is a sibling too)
                for e in self._rq("SELECT id, pack, category, first_at, last_at, traffic_ids FROM intel_events WHERE "
                                  "source_key = ? AND last_at >= ? AND first_at <= ?", (key, lo, hi)):
                    evs[e["id"]] = e
                if talker_of is not None:
                    got, after = 0, (lo, "")
                    while True:                   # oldest first, a page at a time (keyset: never the same row twice)
                        page = self._rq("SELECT id, start, system, radio_id, " + WORDS_SQL + " AS words FROM "
                                        "radio_traffic WHERE source = ? AND (start > ? OR (start = ? AND id > ?)) AND "
                                        "start <= ? ORDER BY start, id LIMIT ?",
                                        (key, after[0], after[0], after[1], hi, TX_PAGE))
                        for t in page:
                            txs[t["id"]] = t
                        got += len(page)
                        if len(page) < TX_PAGE:
                            break
                        if got >= TX_MAX:
                            truncated.append((lo, hi))
                            break
                        after = (page[-1]["start"], page[-1]["id"])
            tids: set = set()
            for e in evs.values():
                try:
                    tids |= {str(t) for t in json.loads(e["traffic_ids"] or "[]")}
                except ValueError:
                    pass
            ordered = sorted(txs.values(), key=lambda t: (t["start"], t["id"]))
            for r in rs:
                lo, hi = float(r["first_at"]) - SIBLING_S, float(r["last_at"]) + SIBLING_S
                got = sorted((e for e in evs.values() if e["id"] != r["id"] and e["first_at"] <= hi
                              and e["last_at"] >= lo), key=lambda e: (abs(e["first_at"] - r["first_at"]), e["id"]))
                got = sorted(got[:SIBLINGS_MAX], key=lambda e: (e["first_at"], e["id"]))
                for e in got:
                    lk = (e["pack"], e["category"])
                    if lk not in labels:
                        p = self.engine.pack(e["pack"]) if hasattr(self.engine, "pack") else None
                        labels[lk] = category_label(p.category(e["category"]) if p else {}, p.label if p else "",
                                                    e["category"])
                out[r["id"]]["siblings"] = [{"id": e["id"], "at": e["first_at"], "category": e["category"],
                                             "label": labels[(e["pack"], e["category"])]} for e in got]
                if talker_of is not None:
                    g = self._gap(r["pack"])
                    near = [t for t in ordered if lo - g <= t["start"] <= hi + g]
                    out[r["id"]]["calls"] = [c for c in console_calls(near, tids, talker_of, g) if lo <= c["at"] <= hi]
                    if any(a <= hi and b >= lo for a, b in truncated):
                        out[r["id"]]["truncated"] = True     # (its span had over TX_MAX transmissions: calls may lack)
        return out

    def _gap(self, pack: str) -> float:
        p = self.engine.pack(pack) if hasattr(self.engine, "pack") else None
        return float(p.window_s) if p is not None else 120.0

    def _rq(self, sql: str, args) -> list[dict]:
        """Search's reads off the store's lock: the calls search's read-only connection (history.py _rq: WAL, it never
        waits for nor holds the lock every console and radio write takes); the store's own without one (tests)."""
        h = getattr(self.cad, "addrs", None)
        return h._rq(sql, args) if h is not None and hasattr(h, "_rq") else self.cad.store.q(sql, args)

    def _heard(self, rows: list[dict], words: list[str]) -> dict[str, set]:
        """{word: the event ids one of whose transmissions has a word starting so}: these events' transmissions only,
        read by their ids (never the whole log). Not fts_radio: another system's transcripts are never indexed there
        (history.py, #419), and these are mostly theirs; this is for the Intel page's readers only (the API's gate)."""
        owner: dict[str, set] = {}
        for r in rows:
            try:
                tids = json.loads(r["traffic_ids"] or "[]")
            except ValueError:
                continue
            for t in tids:
                owner.setdefault(str(t), set()).add(r["id"])
        out: dict[str, set] = {w: set() for w in words}
        pats = {w: re.compile(rf"(?<![a-z0-9]){re.escape(w)}") for w in words}
        keys = list(owner)
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            for t in self._rq("SELECT id, lower(text || ' ' || COALESCE(alt_text, '') || ' ' || "
                                      f"COALESCE(corr_text, '')) AS t FROM radio_traffic WHERE id IN "
                                      f"({','.join('?' * len(part))})", part):
                for w, pat in pats.items():
                    if pat.search(t["t"] or ""):
                        out[w] |= owner[t["id"]]
        return out

    def _notes(self, ids: list[int]) -> dict:
        n = getattr(self.cad.intel_admin, "notes", None) if hasattr(self.cad, "intel_admin") else None
        return n.counts(ids) if n is not None else {}

    def ids(self, q: dict, limit: int) -> list[int]:
        """Every event id of the filters (all pages, newest first), at most limit: the export (notes.py)."""
        f = self.query(q)
        return [r["id"] for r in self.cad.store.q(
            f"SELECT id FROM ({f['inner']}) WHERE {f['outer']} ORDER BY first_at DESC, id DESC LIMIT :lim",
            {**f["args"], "lim": int(limit)})]

    def rows_by_id(self, ids: list[int]) -> list[dict]:
        """These events as the page's rows (level, would, held, decided ...), whatever their date."""
        if not ids:
            return []
        args = {"since": 0, "until": 1e12, **self.classes(), "ids": json.dumps([int(i) for i in ids])}
        inner = (f"SELECT {', '.join('e.' + c.strip() for c in COLS.split(','))}, {HELD_SQL} AS held, "
                 f"{DECIDED_SQL} AS decided FROM intel_events e WHERE e.id IN (SELECT value FROM json_each(:ids))")
        names = source_names(self.cad)
        return [self.row(r, names, {}, []) for r in self.cad.store.q(f"SELECT * FROM ({inner})", args)]

    def _votes(self, ids: list[int], operator: str) -> tuple[dict, dict]:
        """{event id: {verdict: n}} and {event id: [this reader's verdicts]} for the page's events (intel_feedback)."""
        if not ids:
            return {}, {}
        votes: dict = {}
        mine: dict = {}
        for f in self.cad.store.q(f"SELECT event_id, verdict, operator FROM intel_feedback WHERE event_id IN "
                                  f"({','.join('?' * len(ids))}) AND {VOTE_ROWS}", ids):
            v = votes.setdefault(f["event_id"], {})
            v[f["verdict"]] = v.get(f["verdict"], 0) + 1
            if operator and f["operator"] == operator and f["verdict"] not in mine.setdefault(f["event_id"], []):
                mine[f["event_id"]].append(f["verdict"])
        return votes, mine

    def row(self, r: dict, names: dict, votes: dict, mine: list) -> dict:
        try:
            rules = json.loads(r["rules"] or "[]")
        except ValueError:
            rules = []
        try:
            n = len(json.loads(r["traffic_ids"] or "[]"))
        except ValueError:
            n = 0
        p = self.engine.pack(r["pack"]) if hasattr(self.engine, "pack") else None
        key = r["held"] or ""
        held = None
        if r["pushed_at"] is None:
            label, tip = held_label(key, r["mode"])
            held = {"key": key, "label": label, "tip": tip, "detail": self._detail(key, r)}
        level = "push" if r["pushed_at"] is not None else "held" if r["mode"] == "push" else r["mode"]
        decided = r["decided"] or decided_by(rules)
        named = r["precision"] not in (None, "none")
        placed = named and r["lat"] is not None and r["lon"] is not None        # (PLACED's twin: the map's pins)
        return {"id": r["id"], "at": r["first_at"], "last_at": r["last_at"], "status": r["status"], "pack": r["pack"],
                "pack_label": p.label if p else prerows.PACK_LABEL if r["pack"] == prerows.PACK else r["pack"],
                "category": r["category"],
                **({"also": _also(r.get("also"))} if _also(r.get("also")) else {}),
                "label": POSSIBLE_MAYDAY if key == "unconfirmed" else _label(p, r), "level": level,
                "would": self.would({**r, "rules": rules}, key, decided) if held else "",
                "what": r["what_score"], "score_level": r["level"],
                "parts": [[str(x[0]), x[2] if len(x) > 2 else None] for x in rules if x],
                "decided": decided, "source_key": r["source_key"], "source": source_name(names, r["source_key"]),
                "system": r["system"], "place": r["label_full"] if named else "",
                "precision": r["precision"], "confirmed": bool(r["confirmed"]), "town": r["town"],
                "lat": r["lat"] if placed else None, "lon": r["lon"] if placed else None,
                "radius_m": (r["radius_m"] or 0) if placed else 0, "held": held,
                "pushed_at": r["pushed_at"], "n": n, "votes": votes, "mine": mine,
                "near_incident": r["near_incident"], "incident_id": r["incident_id"],
                # no place heard: the town ("<Town> (handoff)" / "(talker)", precision town, basis which; model.py), and
                # who said it and who answered (engine.py _talkers)
                **shown_place(r), "talkers": talkers_of(r),
                # an airport pack's event (#1070): its aircraft, the extra fields in the same row
                **air_shown(r)}

    @staticmethod
    def _detail(key: str, r: dict) -> str:
        if key == "uncorroborated":
            return "no cue · no rule · " + ("unplaced" if r["precision"] == "none" else "unconfirmed place")
        if key in HELD or not key:
            return ""
        return key                              # an engine's value this page doesn't know yet: as it is

    def facets(self, since: float, until: float, names: dict, f: dict | None = None) -> dict:
        """The filters' choices in the range: categories (with their labels) and sources (named), by count. Read again
        only when the events changed or the range moved FACET_S (the last 24 h moves with every poll)."""
        pre = prerows.rev(self.cad.store)
        key = (self._rev(), self._air_rev(), pre and pre["sig"], int(since // FACET_S), int(until // FACET_S))
        if self._facets is not None and self._facets[0] == key:
            return self._facets[1]
        out = self._facets_read(since, until, names, f)
        self._facets = (key, out)
        return out

    def _facets_read(self, since: float, until: float, names: dict, f: dict | None = None) -> dict:
        cats: dict = {}
        srcs: dict = {}
        systems: dict = {}
        sql = ("SELECT pack, category, also, source_key, system, COUNT(*) AS n FROM intel_events WHERE first_at >= "
               ":since AND first_at < :until{hide} GROUP BY pack, category, also, source_key, system")
        args = {"since": since, "until": until}
        got = None
        if f is not None and (f["air"] or f["pre"]):
            try:
                args.update(self.classes())
                hide_e, hide_a, air = [], [], None
                if f["air"]:
                    args.update(upto_air=f["args"]["upto_air"])
                    head = (f"SELECT {', '.join('e.' + c.strip() for c in COLS.split(','))}, {HELD_SQL} AS held, "
                            f"{DECIDED_SQL} AS decided FROM intel_events e WHERE ")
                    hide_e, hide_a = self._fold(f["twins"], head, "", "e.first_at >= :since AND e.first_at < :until",
                                                "a.at >= :since AND a.at < :until", "1", args)
                    air = "a.at >= :since AND a.at < :until AND a.id NOT IN (SELECT value FROM json_each(:hide_a))"
                args.update(hide_e=json.dumps(hide_e), hide_a=json.dumps(hide_a))
                if f["pre"]:
                    args.update({k: f["args"][k] for k in ("upto_ph", "upto_in")})
                beside = self._beside(air, "a.at >= :since AND a.at < :until", f["pre"])
                got = (self.cad.store.q(sql.format(hide=" AND id NOT IN (SELECT value FROM json_each(:hide_e))"), args)
                       + self.cad.store.q(f"SELECT pack, category, also, source_key, system, COUNT(*) AS n FROM "
                                          f"({beside}) GROUP BY pack, category, also, source_key, system", args))
                names = {**names, "adsb": "ADS-B", **prerows.SOURCES}
                if f["air"]:
                    got += self._folded_choices(f["twins"], hide_e, hide_a, args)
            except sqlite3.Error as e:
                self.cad.log(f"CAD: Intel page: pre-alerts not counted ({type(e).__name__})")
        for g in got if got is not None else self.cad.store.q(sql.format(hide=""), args):
            if g["category"]:
                for c in (g["category"], *_also(g.get("also"))):
                    cats[c] = cats.get(c, 0) + g["n"]
            if g["source_key"]:
                s = srcs.setdefault(g["source_key"], {"key": g["source_key"], "name": source_name(names, g["source_key"]),
                                                      "system": g["system"], "n": 0})
                s["n"] += g["n"]
            if g["system"]:
                systems[g["system"]] = systems.get(g["system"], 0) + g["n"]
        labels = {airrows.CATEGORY: "Airport alert level", **prerows.LABELS}
        for p in getattr(self.engine, "packs", []) or []:
            for c, d in p.categories.items():
                labels.setdefault(c, d.get("label") or c)
        return {"categories": [{"key": c, "label": labels.get(c, c), "n": n} for c, n in sorted(cats.items(), key=lambda x: -x[1])],
                "sources": sorted(srcs.values(), key=lambda s: -s["n"]),
                "systems": [{"key": s, "n": n} for s, n in sorted(systems.items(), key=lambda x: -x[1])]}

