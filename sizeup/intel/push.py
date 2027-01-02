"""The push for an intel event: composed from an allow-list of fields, then (push_pii off) scrubbed, failing closed.

    Title  "PD · Smoke / fire reported · Port Chester"         the pack's label, the category's (then those that joined
                                                               it, #1759: "PD · Barricade · EDP · ..."), the town; " ·m" at
                                                               the end when the local model raised it (backing.py)
    Body   "100 Example Ave"                                   line 1, where: the gazetteer's address when the words
                                                               confirm it (user, 2026-11-12); unconfirmed: only the
                                                               street and block ("Example Ave, 100 blk") and
                                                               "(unconfirmed)", the street alone for the 0 block
                                                               (house numbers under 100: never "0 blk"); a number the
                                                               transcript says after a plate / ID / unit / DOB word:
                                                               the street alone (fail closed); none heard: the
                                                               coarse place ("Port Chester (talker)" / "(handoff)", model.py
                                                               shown_place; the title's town: resolved_town),
                                                               else "location not heard"
           "14:32 · high · <Agency> PD dispatch"               line 2: the time, the level, who it was heard
                                                               from (heard: the radio's label, Settings > Radios;
                                                               engine.py _heard; only with push_pii on, and never
                                                               the raw radio ID)
           "N123SA (C172) · 3.1 NM from HPN · 1,400 ft · ..."   line 3, an airport pack's event only (#1070): its
                                                               aircraft (cad.airport_alerts.aircraft_line); its place
                                                               with none heard: the aircraft's fix or "HPN airport"
    Tags   the category's tag, police_car (a police pack)      Priority: the category's
    Click  <public url>/radio?view=police&intel=<id>           behind Cloudflare Access (the engine's LiveSink puts
                                                               the Listen link here instead, and this one on an
                                                               "Open" button: never a URL in the body)
    FYI    a fire-related event with the FD already there (engine.py _fire): the title starts "FYI · ", the body's
           second line ends "FD on scene · #26-000123" (fd_text), its priority the pack's fyi / safety priority. The FD
           cleared (a rekindle): a pre-alert as usual, its second line ending "FD here 14:05 · #26-000123"

Not among its fields: transcript words, a talker as heard (only an admin's label for the radio, push_pii on), a
roster alias, a radio ID, a plate, a date of birth, a person's name. Only the fields above go in, and (push_pii off)
scrub() checks the result anyway: any of the event's
transmissions' talkers / radio IDs / units, a 6+ digit number (a radio ID), a plate-like letters-and-digits token, a
date: the push is not sent and the event says suppressed "scrub" (logged without the text).

push_pii (Settings > Platform > Alerts > Intel, on by default; admin decision, 2026-11-17): intel output is not scrubbed, access
to it is limited instead, so with it on the engine skips scrub() and a name, a plate or another PII token in these
fields passes through. Off: scrub() as above, unchanged. The fields are the same allow-list either way (no transcript
words are added), and the locator's own checks stay (a place label shaped like a plate or an ID is no place:
scrub_label(); a house number the words put after a plate / ID word: the street alone), as they are about where, not
who. ntfy topics are readable by anyone who knows the name (sizeup/notify.py).
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

from sizeup.intel.model import AIR_FALLBACK, resolved_town, shown_place
from sizeup.intel.place import SPACED_PLATE  # noqa: E402  (route labels excepted: "NY 120", "US 1")
HOUSE = re.compile(r"^\s*(\d+)[A-Za-z]?\s+(.+)$")
DATE = re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b(?:dob|d\.o\.b|born)\b", re.I)
RADIO_ID = re.compile(r"\b\d{6,}\b")
PLATE_LIKE = re.compile(r"\b(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{5,8}\b")
OUR_NUMBER = re.compile(r"#\d{2}-\d{6}\b")
DOMAIN_TAG = {"police": "police_car", "fire": "fire_engine", "airport": "airplane"}


def _label_body(label: str, town: str) -> str:
    """The address without its town when the title already says it ("100 Example Ave, Port Chester" -> "100 Example
    Ave")."""
    lab = (label or "").strip()
    if town and lab.lower().endswith(", " + town.lower()):
        lab = lab[: -(len(town) + 2)]
    return lab


def where_text(ev, doubtful: bool = False) -> str:
    """The place as a push says it: the exact address only when confirmed and not doubtful; else street and block, or
    the street alone."""
    if ev.precision == "none":
        return shown_place(ev).get("place", "")        # no place heard: the coarse place (model.py), else none
    if getattr(ev, "basis", "") in AIR_FALLBACK:
        return ev.label_full                           # an airport event's aircraft fix or the field (#1070): as it is
    where = _label_body(ev.label_full, ev.town or "")
    m = HOUSE.match(where) if ev.precision in ("address", "block") else None
    if m:
        n, street = int(m.group(1)), m.group(2).replace("block of ", "").strip()
        if doubtful:
            where = street
        elif not ev.confirmed or ev.precision == "block":
            blk = n // 100 * 100
            where = f"{street}, {blk} blk" if blk else street     # the 0 block (1-99): the street, never "0 blk"
    if not ev.confirmed:
        where += " (unconfirmed)"
    return where


def doubtful_number(label: str, texts) -> bool:
    """The address's house number is one the transcript says right after a plate / ID / unit / DOB word."""
    from sizeup.intel.place import cued_numbers
    m = HOUSE.match(label or "")
    if not m:
        return False
    n = m.group(1)
    return any(re.sub(r"\D", "", tok) == n for t in texts or () for tok in cued_numbers(t))


def category_label(cat: dict, pack_label: str, category: str) -> str:
    """A category's label as shown beside its pack's: without the pack's own label in front ("Area PD: Weapon / shots"
    is unique in Settings; beside "Area PD" it is "Weapon / shots", rules.rules_from)."""
    label = str(cat.get("label") or category)
    pre = f"{pack_label}: " if pack_label else ""
    return label[len(pre):] if pre and label.startswith(pre) and len(label) > len(pre) else label


def also_labels(pack, also) -> list[str]:
    """The words of the categories that joined an event (#1759), as shown beside its lead."""
    name = pack.label if pack else ""
    return [category_label((pack.category(k) if pack else None) or {}, name, k) for k in also or []]


FD_SHOWN = {"on_scene": "FD on scene", "dispatched": "FD dispatched", "there": "FD there"}
FYI = frozenset(FD_SHOWN)


def fd_text(fd: str, number: str = "", at=None, tz=None) -> str:
    """Event.fd as shown, terse: "FD on scene · #26-000123", "FD dispatched", "FD there", "FD here 14:05 · #26-000123"
    (cleared: at, when); "" for none."""
    if fd == "cleared":
        shown = "FD here" + (f" {datetime.fromtimestamp(float(at), tz).strftime('%H:%M')}" if at else "")
    else:
        shown = FD_SHOWN.get(fd or "", "")
    return f"{shown} · #{number}" if shown and number else shown


def compose(ev, pack_label: str, cat: dict, public_url: str = "", tz=None, doubtful: bool = False,
            number: str = "", fd_at=None, heard: str = "", also=()) -> dict:
    """{title, body, tags, priority, click} for the event (never the transcript). number: the incident it is linked
    to (an FYI's "FD on scene · #<number>"); fd_at: when the FD cleared it ("FD here HH:MM"); heard: who it was heard
    from, as Settings > Radios labels the radio ("" none)."""
    if cat.get("highway"):
        return _highway(ev, pack_label, cat, public_url, tz, also)
    town = resolved_town(ev)                  # the one town (model.py): the heard place's, else the coarse one
    fd = fd_text(getattr(ev, "fd", ""), number, fd_at, tz)
    title = " · ".join(x for x in ("FYI" if getattr(ev, "fd", "") in FYI else "", pack_label, category_label(cat, pack_label, ev.category), *also, town) if x)
    if any(str(r[0]).startswith("model.") for r in ev.rules or [] if r):
        title += " ·m"                        # the local model raised it, not the rules alone (backing.py)
    where = where_text(ev, doubtful)
    when = datetime.fromtimestamp(ev.first_at, tz).strftime("%H:%M") if ev.first_at else ""
    # terse, data-first (two lines on a lock screen): where; then when, the level, the FD, who it was heard from
    heard = " ".join(str(heard or "").split())
    # an airport pack's event (#1070, sizeup/intel/airport.py): its aircraft as a third line, the same layout
    from sizeup.intel.airport import line as aircraft_line
    acl = aircraft_line(getattr(ev, "aircraft", None))
    body = "\n".join(x for x in (where or "location not heard", " · ".join(x for x in (when, ev.level, fd, heard) if x),
                                 acl) if x)
    tags = list(dict.fromkeys(t for t in (cat.get("tag") or "", DOMAIN_TAG.get(ev.domain, "")) if t))   # (once each)
    click = ""
    if public_url and ev.id is not None:
        view = "police" if ev.domain == "police" else "all"
        click = f"{public_url.rstrip('/')}/radio?view={view}&intel={quote(str(ev.id))}"
    return {"title": title, "body": body, "tags": tags, "priority": int(ev.priority), "click": click}


SERVICE_LABEL = {"police": "PD", "ems": "EMS", "fire": "FD", "transit": "Transit"}


def _highway(ev, pack_label: str, cat: dict, public_url: str = "", tz=None, also=()) -> dict:
    """A "highway": true category's push (sizeup/intel/highway.py): "PD · Crash · I-287 WB near exit 10 (Sample PD)";
    body "I-287 WB exit 10 · Sampletown" (the route alone: "· exit not heard"), then the time and the level (the rules'
    confidence: low / medium / high). Never transcript words."""
    from sizeup.intel.highway import title_where
    label = ev.label_full if ev.precision != "none" else ""
    where = title_where(label)
    head = SERVICE_LABEL.get(str(getattr(ev, "service", "") or ""), pack_label)
    title = " · ".join(x for x in (head, category_label(cat, pack_label, ev.category), *also, where) if x)
    if getattr(ev, "dept", ""):
        title += f" ({ev.dept})"
    if any(str(r[0]).startswith("model.") for r in ev.rules or [] if r):
        title += " ·m"
    line = " · ".join(x for x in (label, ev.town or "", "" if ev.lat is not None or not label else "exit not heard") if x)
    when = datetime.fromtimestamp(ev.first_at, tz).strftime("%H:%M") if ev.first_at else ""
    body = "\n".join((line or "location not heard", " · ".join(x for x in (when, ev.level) if x)))
    click = f"{public_url.rstrip('/')}/radio?view=all&intel={quote(str(ev.id))}" if public_url and ev.id is not None else ""
    return {"title": title, "body": body, "tags": [t for t in (cat.get("tag") or "",) if t], "priority": int(ev.priority),
            "click": click}


def scrub_label(label: str, forbidden=()) -> str:
    """The same checks on a place's label alone (before it becomes an event's place)."""
    return scrub({"title": "", "body": label or ""}, forbidden)


def scrub(msg: dict, forbidden=()) -> str:
    """"" when the composed push is clean, else why not (a category only, never the text)."""
    text = f"{msg.get('title', '')}\n{msg.get('body', '')}"
    text = OUR_NUMBER.sub("", text)        # our own incident's number (an FYI's "#26-000123"): never a radio ID
    low = text.lower()
    for f in forbidden:
        f = str(f or "").strip()
        # a number alone is caught by RADIO_ID (6+ digits); a short one may be the house number itself
        if len(f) >= 3 and re.search(r"[A-Za-z]", f) and re.search(rf"(?<![a-z0-9]){re.escape(f.lower())}(?![a-z0-9])", low):
            return "talker"
    if RADIO_ID.search(text):
        return "radio_id"
    if SPACED_PLATE.search(text):
        return "plate"
    if DATE.search(text):
        return "date"
    if PLATE_LIKE.search(text):
        return "plate"
    return ""
