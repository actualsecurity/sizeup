"""What is alert-worthy now, read from the CAD's own tables. The ONE place a phone's text is made.

A push may carry the call's type and address, unit ids for an emergency and the channel. Never comments, remarks or
notes, a caller, patient details, anyone's name, or what was heard on the radio: no column that holds those is put in a
title or a body here; a title is made of fixed labels and list names. An address is only one that parsed
(sizeup/cad/sources.py alert_location), never free text.

One exception (the admin, 2026-12-27: the app never says less than ntfy): an airport pre-alert's body carries what was
heard, as ntfy's does (airport()). Never who answered it, nor a reason typed.

Each reader returns Alerts for rows of the last LOOK_S, so a later change or ending of the same row is seen. An Alert's
`ended` says its title and body are now the closing words."""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Callable

from sizeup import addrunit, airport_watch
from sizeup.cad import alarms as cad_alarms
from sizeup.cad import pagenest
from sizeup.cad import worse
from sizeup.cad.airport import ALERTS as airport_codes
from sizeup.cad.airport import _NATURES as airport_natures
from sizeup.cad.airport import _norm as _airport_norm
from sizeup.cad.airport import fields as airport_fields
from sizeup.cad.airport_alerts import told as airport_told
from sizeup.cad.alarms import held_until_clear
from sizeup.cad.sources import FEED_SOURCE, MATCH_WINDOW_S, PAGE_SOURCE, PAGING, alert_location
from sizeup.cad.store import TZ
from sizeup.cad.upgrade import UPGRADE, read_upgrade
from sizeup.context_bundle import alert_aircraft, ended as ended_as
from sizeup.incoming import words as page_words
from sizeup.logerr import kind as errkind

STREETS_WAIT_S = 0.2                    # a look that waited longer for the street lists says so in the log
LOOK_S = 4 * 3600                       # how long after a call its changes and ending still reach phones
# kind -> seconds after which a new alert is stale: not sent, and APNs drops it
TTL = {"dispatch": 600, "prealert": 300, "emergency": 900, "aircraft": 900, "radio": 600}
CALL_SOURCES = ("CAD feed", PAGE_SOURCE)
# The CAD's tables whose committed changes wake the watcher (service.py). One left out is still read at the next tick.
# Not the busy ones a reader only consults (events, radios, units, meta): what changes an alert writes one of these.
WATCHED = frozenset((
    "incidents", "incident_upgrades", "incident_page_emergencies", "incident_merges", "incident_worse",  # dispatches
    "page_merges", "page_full", "source_reports", "assignments",
    "prealerts", "incoming_pages",                                                                      # prealerts
    "alarms", "airport_alerts", "airport_due",                                                          # alarms, airport
    "intel_events"))                                                                                    # radio
UNIT_PART = re.compile(r"(Apt|Unit|Ste|Rm|Fl|Bldg) [A-Za-z0-9-]{1,6}|#[A-Za-z0-9-]{1,6}")
TITLE_MAX, BODY_MAX = 120, 200
# A non-emergency feed or page event sounds like any other alert, never critically. False: critical like a dispatch.
NON_EMERGENCY_QUIET = True
LINK_WAIT_S = 10                        # how long a new feed incident may still be without its report
NO_ADDRESS = "Location not confirmed"


@dataclass(frozen=True)
class Alert:
    id: str                             # "<kind>:<row>"
    kind: str
    title: str
    body: str
    at: float                           # its TTL counts from here
    ended: bool = False
    incident: str = ""
    drill: bool = False
    born: float = 0.0                   # when the CAD row was made: the same number with another one is another call
    quiet: bool = False                 # it sounds, never critically (a non-emergency event)
    escalation: int = 0                 # rises with a new thing to hear (a mayday, an airport level, a repeat push)
    skip: str = ""                      # not to be sent: "late" (counted in Health), "notice" (an alarm not yet one)
    merged_into: str = ""               # this row is now part of that alert: carried over, never "Cancelled"
    raised: float = 0.0                 # when the escalation happened, 0: not known
    tell: bool = False                  # still told though ended: a cleared alarm heard, a page matched to its call
    newest: float = 0.0                 # a pre-alert's newest source (a second one restarts its window)
    told_only: bool = False             # never a new alert: only what follows one already given (updates, the close)
    first_until: float = 0.0            # a radio alarm: no first alert starts after this (as ntfy's), 0: no limit
    heard: float = 0.0                  # a mayday still open (no All clear): when it was heard on the radio, else 0
    # what in it is worth another send (its position moves all the time), three parts (_matter): the title and "not
    # dispatched"; what else it says; the newest words that said something new, empty when there are none (any more).
    # "": any word is
    matter: str = ""
    poor: bool = False                  # not read whole: in fewer words, which never replace better ones (service.py)

    @property
    def expires(self) -> float:
        return self.at + TTL[self.kind]


class Read(list):
    """What a reader returns: its Alerts, and the rows it could not read whole (faults: "airport 7: KeyError"), which
    Health shows. A bad row never costs the others."""

    def __init__(self):
        super().__init__()
        self.faults: list[str] = []


def _line(s, limit: int) -> str:
    """One line of printable text."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(s or "")).split())[:limit]


def _cut(s, limit: int) -> str:
    """One line of at most limit characters, cut between words."""
    text = _line(s, 10_000)
    if len(text) <= limit:
        return text
    head = text[:limit - 1]
    if text[limit - 1] != " " and " " in head:
        head = head.rsplit(" ", 1)[0]
    return head.rstrip(" ·,;:-") + "…"


def _hm(at) -> str:
    return f"{datetime.fromtimestamp(float(at), TZ):%H:%M}" if at else ""


def address_of(inc: dict) -> str:
    """The incident's address as a phone may carry it, "" when nothing parsed."""
    text = str(inc.get("address_alert") or "")
    if not text:
        text = alert_location(str(inc.get("address") or "")) or alert_location(str(inc.get("geo_label") or ""))
        unit = str(inc.get("unit") or "").strip()
        if text and UNIT_PART.fullmatch(unit):
            text = addrunit.shown(text, unit)
    return _line(text, BODY_MAX)


def _type_of(cad, inc: dict) -> str:
    parts: list[str] = []
    for table, code in (("event_types", inc.get("type")), ("event_subtypes", inc.get("subtype"))):
        name = _line(cad.lists.name(table, code), 60) if code else ""
        if name and name.casefold() not in (p.casefold() for p in parts):
            parts.append(name)
    return " · ".join(parts) or "New call"


def _survivor(cad, iid: int) -> int:
    """The incident this one was folded into (a page card attached, swept or merged; a feed's duplicate), else 0: the
    CAD's own record (cad/store.py incident_merges), followed to the end."""
    seen, at = {iid}, iid
    while True:
        r = cad.store.one("SELECT m.into_id FROM incident_merges m JOIN incidents i ON i.id = m.incident_id "
                          "WHERE m.incident_id = ? AND i.status IN ('dismissed', 'closed')", (at,))
        if r is None or r["into_id"] in seen:
            break
        at = r["into_id"]
        seen.add(at)
    return at if at != iid else 0


# a page's card is made a moment before it is put inside its call: for this long its report's own word is taken
NESTING_S = 30.0


def _nested_in(cad, r: dict, now: float) -> int:
    """The county call this page's card is shown inside (#1228, "Same call?"), else 0: the same call to a phone, one
    alert. One taken out as maybe another call is a call of its own again; one taken out only because that call is over
    stays part of it."""
    if r["source"] != PAGE_SOURCE or r["status"] != "queued":
        return 0
    row = cad.store.one("SELECT into_id FROM page_merges WHERE card_id = ? AND nested = 1 UNION ALL "
                        "SELECT into_id FROM page_full WHERE card_id = ? AND why = ? AND into_id IS NOT NULL",
                        (r["id"], r["id"], pagenest.CALL_OVER))
    if row is not None:
        return int(row["into_id"])
    if now - r["created_at"] > NESTING_S or cad.store.one(
            "SELECT 1 AS x FROM page_merges WHERE card_id = ? UNION ALL SELECT 1 FROM page_full WHERE card_id = ?",
            (r["id"], r["id"])):
        return 0
    rep = cad.store.one("SELECT data FROM source_reports WHERE source = ? AND ref = ?", (PAGING, str(r["source_ref"] or "").removeprefix("monitor:")))
    offer = json.loads((rep or {}).get("data") or "{}").get("merge_offer") or {}
    return int(offer["into"]) if offer.get("nest") is True else 0


def _first_seen_late(cad, r: dict, now: float) -> bool | None:
    """A feed's event first seen long after its dispatch (an outage, a first run): the CAD's own note says so, but it is
    written after the incident is, so the feed's own time is read too. None: not known yet."""
    if r["old"]:
        return True
    if r["source"] == PAGE_SOURCE:                               # a page from while the station was cut off (#1594)
        return now - r["created_at"] > MATCH_WINDOW_S and cad.store.made_late(r)
    if r["source"] != FEED_SOURCE:
        return False
    parts = str(r["source_ref"] or "").split(":", 2)
    rep = cad.store.one("SELECT data, incident_id FROM source_reports WHERE source = ? AND ref = ?",
                        (parts[1], parts[2])) if len(parts) == 3 else None
    if rep is None or rep["incident_id"] is None:
        return None if now - r["created_at"] < LINK_WAIT_S else False
    times = json.loads(rep["data"] or "{}").get("times") or {}
    sent = times.get("dispatched") or (min(times.values()) if times else None)
    return bool(sent) and r["created_at"] - float(sent) > MATCH_WINDOW_S


# The calls made since then, and the ones that became urgent since then however old: each look-up on its own index
# (this runs every second under the CAD's lock; an OR would read every event there is).
DISPATCH_SQL = (
    "SELECT i.id, i.type, i.subtype, i.address, i.address_alert, i.geo_label, i.unit, i.emergency, i.source, "
    "i.source_ref, i.status, i.disposition, i.created_at, u.at AS upgraded, EXISTS (SELECT 1 FROM events e WHERE e.incident_id = i.id AND e.kind = 'feed' AND "
    "e.text LIKE '%first seen % after its dispatch') AS old FROM incidents i "
    "LEFT JOIN incident_upgrades u ON u.incident_id = i.id "
    "WHERE i.id IN (SELECT id FROM incidents INDEXED BY incidents_created WHERE created_at >= ? "
    "UNION ALL SELECT incident_id FROM incident_upgrades INDEXED BY incident_upgrades_at WHERE at >= ? "
    "UNION ALL SELECT incident_id FROM incident_page_emergencies INDEXED BY incident_page_emergencies_at "
    "WHERE at >= ?)")


def dispatches(cad, now: float, since: float) -> list[Alert]:
    # not while a county event is being applied: the call is made and its page put inside it in one step
    with cad.sources._lock:
        return _dispatches(cad, now, since)


# (#1585) a new page card's alert waits this long at most for its second reading, and one composed this soon after its
# card (held, or a restart in between) still lives its whole TTL from then
HOLD_S = 20.0
HELD_TTL_S = 60.0
AHEAD_S = 5.0                # what is made while a look waits for it is a little newer than that look's `now`
_WAIT_SAID: set[str] = set()
_HELD: dict[tuple[int, float], float] = {}    # a page card (id, made at) -> the last look that held its alert back (moments)


def within(now: float, then: float, span: float) -> bool:
    """Less than span ago, or just now. (A clock set back by more never holds anything.)"""
    return -AHEAD_S <= now - then < span


def _waits(cad, r: dict, now: float) -> bool:
    """This page card's alert waits (the card itself shows at once): unconfirmed, its second reading still coming, and
    an open county call it may turn out to be. Any trouble: it alerts now, and the trouble is logged once. A card a
    person dismisses while it waits sends no alert at all: they have said it is no call."""
    try:
        owed = getattr(cad, "second_owed", None)
        held = bool(owed is not None and r["source"] == PAGE_SOURCE and r["status"] == "queued" and not r["geo_label"]
                    and within(now, float(r["created_at"]), HOLD_S) and owed(r["source_ref"])
                    and cad.sources.may_be_a_county_call(cad.store.incident(r["id"])))
        if held:
            _HELD[(r["id"], float(r["created_at"]))] = now
            if len(_HELD) > 200:
                _HELD.pop(next(iter(_HELD)), None)
        return held
    except Exception as e:  # noqa: BLE001 - never a reason to keep an alert back
        said = errkind(e)
        if said not in _WAIT_SAID:                  # once: a hold that stopped working is seen
            _WAIT_SAID.add(said)
            with contextlib.suppress(Exception):
                cad.log(f"push: the wait for a second reading: {said}")
        return False


def _dispatches(cad, now: float, since: float) -> list[Alert]:
    rows = cad.store.q(DISPATCH_SQL, (since, since, since))
    out = []
    calls_from = float(cad.store.meta_get("quiet_calls_from") or 0)
    county_closed = cad.sources.county_closed()      # a card kept for a person: nothing new is said of it
    pages = cad.store.page_emergencies([r["id"] for r in rows if not r["emergency"]])   # (the rule notices go by too)
    got_worse = worse.told(cad.store, [r["id"] for r in rows], phone=True)
    answered = cad.sources.offer_closed()           # a waiting page whose call closed: never pushed as a new one
    upgrades = worse.upgrade_cards(cad.store, [r["id"] for r in rows])
    for r in rows:
        page = pages.get(r["id"])
        if page:                                                 # (a nested card counts as one attached to it would)
            r = dict(r, paged=max(page["at"], r["created_at"]) if page["nested"] else page["at"],
                     page_type=page["type"], page_subtype=page["subtype"])
        else:
            r = dict(r, paged=None, page_type="", page_subtype="")
        paged = bool(r["paged"])                                 # an emergency page on a non-emergency event
        now_is = got_worse.get(r["id"])                          # it turned worse (cad/worse.py): sounds again
        emergency = bool(r["emergency"]) or paged or bool(now_is)
        # New alerts: the feed's and a page's events, emergencies, and a non-emergency call typed in (never a notice).
        # Any other row still follows an alert it once gave (a call made a notice, an emergency unticked).
        told_only = not (r["source"] in CALL_SOURCES or emergency
                         or (r["created_at"] >= calls_from and not cad.store.notice(r["id"])))
        aid, born = f"dispatch:{r['id']}", float(r["created_at"])
        kept = r["id"] in county_closed
        if kept and r["status"] == "queued":
            continue                                             # left on the queue: its alert stays as it is
        told_only = told_only or kept or r["id"] in answered
        survivor = _survivor(cad, r["id"]) or _nested_in(cad, r, now)
        if survivor:
            out.append(Alert(aid, "dispatch", "", "", born, born=born, merged_into=f"dispatch:{survivor}",
                             told_only=told_only))
            continue
        # it counts from when it happened
        upgraded = float((r["paged"] if paged else r["upgraded"]) or 0) if emergency else 0.0
        if now_is:                                               # (a page heard after it is no second sound)
            upgraded = max(float(r["upgraded"] or 0), now_is["at"])
        if kept and upgraded <= float(cad.store.incident(r["id"])["accepted_at"] or 0):
            upgraded, now_is = 0.0, None                         # the accept itself sounds nothing
        late = False if upgraded else _first_seen_late(cad, r, now)
        if late is None:
            continue
        if not paged and not now_is and _waits(cad, r, now):
            continue
        where = address_of(r)
        if r["source"] == PAGE_SOURCE and not r["geo_label"]:
            where = f"{where} (unconfirmed)" if where else NO_ADDRESS
        title, ended = _type_of(cad, r), r["status"] in ("closed", "dismissed")
        if paged:                                                # what the page said, not the event's own type
            title = (_type_of(cad, {"type": r["page_type"], "subtype": r["page_subtype"]}) if r["page_type"]
                     else "Emergency page")
        if r["id"] in upgrades:                                  # an upgrade with no call to put it on
            title = _line(f"Upgrade: {title}", TITLE_MAX)
        if now_is and not ended:
            said, _, heard = now_is["label"].partition(". Page says ")
            # nothing but the word: the call's type says what (a bare "Upgrade" reads as it did where PCFD dispatches)
            if said == "Update" or said == "Upgrade" and cad.auto.mode() == "60control":
                said = f"{said}: {title}"
            said = said if said.startswith(("Upgrade", "Update:")) else f"Now: {said}"
            title = _line(f"{said}. Page says {heard}" if heard else said, TITLE_MAX)
            if heard:                                            # both addresses where the crew looks for one
                where = f"{where or NO_ADDRESS} · page says {heard.split(', ')[0]}"
        if ended:
            word = "Call closed" if r["status"] == "closed" else "Cancelled"
            title, where = word, " · ".join(x for x in (title, where) if x)
        out.append(Alert(aid, "dispatch", title, where or NO_ADDRESS, max(born, upgraded), ended, str(r["id"]), born=born,
                         quiet=NON_EMERGENCY_QUIET and not emergency, skip="late" if late else "", raised=upgraded,
                         first_until=born + HELD_TTL_S if r["source"] == PAGE_SOURCE and not upgraded
                         and within(now, born, HELD_TTL_S) else 0.0, told_only=told_only, escalation=int(now_is["at"]) if now_is else 0))
    return out


PRE_ENDED = {"matched": "The call is in", "dismissed": "Dismissed", "expired": "No call came",
             "cancelled": "Cancelled"}


def whole(cad, a: Alert) -> bool:
    """Does a new alert say already all it will a moment later (#1764)? What makes one is in its first commit, or under
    the lock its reader waits for, but for two: an alarm's unit and call, and whose it is, are worked out a few commits
    after its row (Alarms._announce), and a page's card is marked an upgrade ("Upgrade: ...") just after it is made."""
    num = int(a.id.rpartition(":")[2]) if a.kind in ("emergency", "dispatch") else 0
    if a.kind == "emergency":
        return cad.store.one("SELECT 1 AS x FROM alarms WHERE id = ? AND COALESCE(pushed, 1) != 0", (num,)) is not None
    if a.kind == "dispatch":
        r = cad.store.one("SELECT p.data FROM incidents i JOIN source_reports p ON p.source = ? AND p.ref = "
                          "substr(i.source_ref, 9) WHERE i.id = ? AND i.source = ?", (PAGING, num, PAGE_SOURCE))
        words = (json.loads(r["data"] or "{}").get("words") or [""])[0] if r else ""
        return read_upgrade(str(words)) != UPGRADE or num in worse.upgrade_cards(cad.store, [num])
    return True


def prealerts(cad, now: float, since: float) -> list[Alert]:
    # not while a ring or a press is being recorded: a call already made for it is put on it a commit later
    with getattr(getattr(cad, "prealert", None), "_lock", None) or contextlib.nullcontext():
        return _prealerts(cad, now, since)


def _prealerts(cad, now: float, since: float) -> list[Alert]:
    if not cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'prealerts'"):
        return []
    rows = cad.store.q("SELECT id, at, status, incident_id FROM prealerts WHERE at >= ? AND test = 0", (since,))
    out = []
    for r in rows:
        ended = r["status"] != "open"
        # the incoming-page button on it (#1229): what it changes
        page = _page_words(cad, r["id"])
        title, body, over, newest, joined = page or ("Possible call", "Station phone ringing",
                                                     "Station phone ringing", float(r["at"]), 0.0)
        out.append(Alert(f"prealert:{r['id']}", "prealert",
                         PRE_ENDED.get(r["status"], "Dismissed") if ended else _line(title, TITLE_MAX),
                         over if ended else body, float(r["at"]),
                         ended, str(r["incident_id"] or ""), born=float(r["at"]), newest=newest,
                         escalation=int(bool(joined)), raised=joined,      # (a press that joins a ring is heard too)
                         tell=bool(page) and r["status"] == "matched" and now - newest < TTL["prealert"]))
    return out


def _page_words(cad, pid: int):
    return page_words(cad.store, pid, lambda code: _line(cad.lists.name("event_types", code), 60))


def page_on(cad, alert: str) -> dict | None:
    """For a pre-alert with the button on it, as it stands: its status, its call, who pressed, when the phone rang
    (None: it did not), that person's other pages of the last hour, and the title and body it has while it stands. None:
    the phone alone."""
    num = alert.partition(":")[2]
    page = _page_words(cad, int(num)) if num.isdigit() else None
    if page is None:
        return None
    r = cad.store.one("SELECT i.*, p.status, p.incident_id FROM incoming_pages i JOIN prealerts p ON p.id = "
                      "i.prealert_id WHERE p.id = ?", (int(num),))        # (i.*: a row from before another_call has none)
    if r is None:
        return None
    others = cad.store.q("SELECT prealert_id FROM incoming_pages WHERE person_id = ? AND prealert_id != ? AND "
                         "paged_at > ?", (r["person_id"], int(num), r["paged_at"] - 3600))
    return dict(r, another_call=bool(r.get("another_call")), others=[f"prealert:{o['prealert_id']}" for o in others],
                title=_line(page.title, TITLE_MAX), body=page.body)


def _units(cad, a: dict) -> str:
    """The alarm's units, only ones on the CAD's units list (never a radio's alias as a person typed it)."""
    codes = [c.strip() for c in str(a.get("rig") or "").split(",")] + [str(a.get("unit") or "").strip()]
    out = [c for c in dict.fromkeys(codes) if c and cad.store.one("SELECT 1 AS x FROM units WHERE name = ?", (c,))]
    return ", ".join(out[:4])


def should_alert(cad, alert: str) -> bool:
    """"Should this alarm's alert go to phones?", as the facts are now: the CAD's rule (Alarms.push_decision), a pure
    read. A yes the CAD already announced (Alarms.on_push) stands: PushService keeps that record. Whether it was sent,
    is cleared or is too old is push's own."""
    num = alert.partition(":")[2]
    return not num.isdigit() or bool(cad.alarms.push_decision(int(num)).push)


def has_words(cad, alert: str) -> bool:
    """Alarm words were heard on this radio alarm: ntfy still tells one first due after its All clear; a button alone
    that was resolved, never."""
    num = alert.partition(":")[2]
    r = cad.store.one("SELECT keywords FROM alarms WHERE id = ?", (int(num),)) if num.isdigit() else None
    try:
        return bool(r and json.loads(r["keywords"] or "[]"))
    except (ValueError, TypeError):              # something was heard, though it can't be read (as held_until_clear)
        return True


def button_until(cad, alert: str) -> float:
    """When a button alarm's first alert is too late (first_alert_until, as the alarm stands now), 0: no limit."""
    num = alert.partition(":")[2]
    r = cad.store.one("SELECT * FROM alarms WHERE id = ?", (int(num),)) if num.isdigit() else None
    return _first_until(r) if r else 0.0


def _first_until(r: dict) -> float:
    """cad_alarms.first_alert_until, counted from when it was raised if the alarm's own times can't be read."""
    try:
        return cad_alarms.first_alert_until(r)
    except (ValueError, TypeError):
        return float(r["created_at"]) + cad_alarms.MAX_AGE_S * cad_alarms.LATE_FILL_SLACK


def is_cleared(cad, alert: str) -> bool:
    """The All clear has been given, as the alarm stands this moment: asked before every send of it."""
    num = alert.partition(":")[2]
    r = cad.store.one("SELECT clear_at FROM alarms WHERE id = ?", (int(num),)) if num.isdigit() else None
    return bool(r and r["clear_at"])


def alarms(cad, now: float, since: float) -> list[Alert]:
    """Our maydays and emergency buttons (level "alarm"), and aircraft emergency squawks."""
    rows = cad.store.q(
        "SELECT a.*, i.address, i.address_alert, i.geo_label, "
        f"i.unit AS place_unit, ({held_until_clear('a')}) AS open_heard FROM alarms a LEFT JOIN incidents i ON i.id = a.incident_id WHERE a.created_at >= ?",
        (since - 2 * TTL["emergency"],))      # (past the 4 h a mayday stays news, so its All clear is still seen)
    out = Read()
    for r in rows:
        try:
            a = _squawk(r, out) if r["source"] == "adsb" else _alarm(cad, r, out)
        except Exception as e:  # noqa: BLE001 - one bad row never costs another its alert
            out.faults.append(f"alarm {r['id']}: {type(e).__name__}")
            continue
        if a is not None:
            out.append(a)
    return out


def _squawk(r: dict, out: Read) -> Alert:
    """An aircraft's emergency, from its own data (who, what, how high, where): all of ntfy's line."""
    at, ended = float(r["created_at"]), bool(r["ack_at"]) and str(r["ack_by"]).startswith("ADS-B")
    title = ("DRILL: " if r["drill"] else "") + ("Aircraft emergency ended" if ended else "Aircraft emergency near HPN")
    try:
        how = how_ended({"status": "ended", "note": r["ack_by"], "outcome_at": r["ack_at"]}) if ended else ""
        body = _cut(" · ".join(x for x in (how, _line(r["text"], 600) or str(r["subject"]).capitalize()) if x), BODY_MAX)
    except Exception as e:  # noqa: BLE001 - told in fewer words, and in Health
        out.faults.append(f"squawk {r['id']}: {type(e).__name__}")
        body = _line(str(r["subject"]).capitalize(), BODY_MAX)
    return Alert(f"aircraft:squawk-{r['id']}", "aircraft", title, body or "See the app", at, ended, drill=bool(r["drill"]),
                 born=at, matter=_matter(title + body))


def _alarm(cad, r: dict, out: Read) -> Alert:
    """A mayday or an emergency button. One whose details can't be read is told all the same, as a "Radio emergency", at
    the same level and with the same sound; whose it is stays the CAD's rule (should_alert), which says yes in doubt.
    Raises when its time, its level or its All clear can't be read (Health says so)."""
    if r["level"] not in ("alarm", "notice"):
        raise ValueError("level")
    at = float(r["created_at"])                  # (one raised late counts from when it was raised, as ntfy sends it)
    ended = float(r["clear_at"] or 0) > 0

    def read(fn: Callable, instead):
        try:
            return fn()
        except sqlite3.Error:                    # (a busy database, not a bad row: the next look tells it in full)
            raise
        except Exception as e:  # noqa: BLE001 - told without it, and in Health
            if (why := f"alarm {r['id']}: {type(e).__name__}") not in out.faults:
                out.faults.append(why)
            return instead
    words = read(lambda: _alarm_words(cad, r, at), None)
    what, body, mayday = words or ("Radio emergency", "See the app", False)
    drill = read(lambda: bool(int(r["drill"] or 0)), False)
    if ended:
        what = f"All clear: {what}"
    elif read(lambda: float(r["ack_at"] or 0) > 0, False):
        what = f"Acknowledged: {what}"
    if drill:
        what = f"DRILL: {what}"
    return Alert(f"emergency:{r['id']}", "emergency", _line(what, TITLE_MAX), body, at, ended,
                 str(r["incident_id"] or ""), drill, born=at, escalation=int(mayday),
                 raised=read(lambda: float(r["updated_at"] or 0), at),
                 skip="notice" if r["level"] == "notice" else
                 "" if should_alert(cad, f"emergency:{r['id']}") else "not_ours",
                 heard=read(lambda: float(r["at"] or at), at) if r["open_heard"] and not drill else 0.0,
                 tell=has_words(cad, f"emergency:{r['id']}"), first_until=_first_until(r),
                 poor=words is None)


def _alarm_words(cad, r: dict, at: float) -> tuple[str, str, bool]:
    """(what, the body, words heard were a mayday). Fixed labels only: never a word heard on the radio."""
    words = [str(k) for k in json.loads(r["keywords"] or "[]")]
    mayday = any(w.replace(" ", "").startswith("mayday") for w in words)
    what = " · ".join(x for x in ("MAYDAY" if mayday else "", "Emergency button" if r["emergency"] else "") if x)
    what = what or "Radio emergency"
    if mayday and r.get("unconfirmed"):                    # (#1664: one model's word, no second answer)
        what += " (not confirmed)"
    units = _units(cad, r)
    on = f"on {_line(r['channel'], 30)}" if r["channel"] else ""
    place = address_of({"address": r["address"], "address_alert": r["address_alert"], "geo_label": r["geo_label"],
                        "unit": r["place_unit"]}) if r["incident_id"] else ""
    body = " · ".join(x for x in (" ".join(x for x in (units, on) if x), place) if x) or "See the app"
    if r["late"]:
        what = f"{what} (raised {max(1, round(float(r['late']) / 60))} min late)"
    said = f" · heard {datetime.fromtimestamp(float(r['at'] or at), TZ):%H:%M}" if mayday else ""
    return what, _line(body, BODY_MAX - len(said)) + said, mayday


def how_ended(r: dict) -> str:
    """"Aircraft landed 17:22": how an airport_alerts row ended, as the page and the app say it (context_bundle.ended)."""
    return f"{ended_as(r)['words']} {_hm(r['outcome_at'])}".strip()


def _matter(head: str, rest: str = "", news: str = "") -> str:
    return "/".join(hashlib.sha256(x.encode("utf-8", "replace")).hexdigest()[:16] if x else "" for x in (head, rest, news))


_LEVEL_HIT = re.compile(r"alert level (\d)")


def _facts(text: str) -> dict[str, set[str]]:
    """What a transmission on an alert level says of the aircraft, as sets of words: every problem named, not the first."""
    f, norm = airport_fields(text), _airport_norm(text)
    problems = [name for rx, name in airport_watch.PROBLEM_60 if rx.search(norm)]
    problems += [name for rx, name, _ in airport_natures                   # (none that is one of those in other words)
                 if (m := rx.search(norm)) and not any(p.search(m.group(0)) for p, _ in airport_watch.PROBLEM_60)]
    found = {**airport_watch.facts(norm), "problem": " ".join(problems), **{k: f.get(k) for k in ("acft_eta", "acft_souls", "acft_fuel", "acft_cargo")}}
    return {k: set(str(v).casefold().split()) for k, v in found.items() if v not in (None, "")}


def _news(snips: list[dict], level: dict) -> str:
    """The newest transmission with something new in it. Talk with nothing matched (no hits) is none, nor is the
    declaration read back or repeated with nothing the alert, or an earlier one, did not say."""
    known = {k: set(str(v).casefold().split()) for k, v in level.items() if k in ("type", "problem", "runway", "final_nm")}
    news = ""
    for s in snips:
        hits = s.get("hits") or []
        if not hits:
            continue
        text = str(s.get("text"))
        if not all(_LEVEL_HIT.fullmatch(str(h)) for h in hits):
            news = text
            continue
        for k, words in _facts(text).items():
            if not words <= known.get(k, set()):
                known[k] = known.get(k, set()) | words
                news = text
    return news


# a pre-alert's own title (atc.py, airport_watch.py level_title) without what the phone's title says already
_TITLE_HEAD = re.compile(r"^(?:HPN ATC: |AIRCRAFT EMERGENCY · |HPN Alert \d(?: · standby)?(?: · |$))")
HEARD_MIN = 60                          # room kept for what was heard: the aircraft's lesser details give way


def _airport_words(cad, r: dict, busy: bool) -> tuple[str, str, str]:
    """(an airport pre-alert's title, its body, what in them matters: Alert.matter). What it is about, the newest words
    heard, the aircraft, the place, that nobody is sent, how sure: ntfy's facts (airport_told), in BODY_MAX.
    busy: a call at the airport is being run."""
    data, over = r["data"], r["status"] != "open"
    level = data.get("alert_level") or {}
    title = _airport_title(cad, r, level)
    # not the county's event type, kept with the transmissions as "<feed>: <type>" (nobody said it), nor one that
    # declares another level than the alert has now (an earlier one, or one misheard and corrected since)
    snips = [s for s in data.get("snippets") or [] if not str(s.get("text")).startswith(f"{s.get('channel')}: ")
             and all(m.group(1) == str(level.get("level")) for h in s.get("hits") or [] if (m := _LEVEL_HIT.fullmatch(str(h))))]
    mine = [cad.airport_alerts._where(r["id"], x) for x in alert_aircraft(r, level)]     # (where a found one is now)
    say = airport_told({**r, "data": {**data, "snippets": snips, "aircraft": mine}}, cad.clock())
    heard = [x for x in reversed(say["heard"]) if x.strip()]
    acft = [x for x in _line(say["aircraft"], 300).split(" · ") if x]
    what = _TITLE_HEAD.sub("", _line(r["title"], 200))
    for who in (acft[:1] + acft[0].split(" (")[:1]) if acft else ():       # (named once)
        what = what.removesuffix(f" · {who}").removesuffix(f": {who}")
    # ("Probable aircraft " is over and above the name's room: the callsign is kept)
    what, acft[:1] = _cut(what, 70), [_cut(x, 43 if x.startswith("Probable aircraft ") else 25) for x in acft[:1]]
    if over:
        how = how_ended(r)
        # (how a cancel on the radio was said, as ntfy's words were: the first look at whether it was read right)
        words = [how, what, *acft[:1]]
        said = heard[:1] if str(r["note"]).startswith("60 Control:") else []
        room = BODY_MAX - len(" · ".join(x for x in words if x)) - 5
        body = " · ".join(x for x in (*words, *(f"“{_cut(t, room)}”" for t in said if room >= 20)) if x)
        return title, _cut(body, BODY_MAX), _matter(title + how)
    place = _cut(re.sub(r"^approx\. location: (?:about )?", "approx. ", re.sub(r" \([^()]*\)$", "", say["location"])), 60)
    alone = _alone(r, busy)
    sure = [] if level else [say["confidence"]]                            # (a declared level is no guess)
    room = 0
    while True:
        rest = [x for x in (what, *acft, place, alone, *sure) if x]
        room = BODY_MAX - len(" · ".join(rest)) - 5                        # (its quotes and separator)
        if not heard or room >= HEARD_MIN:
            break
        if sure or len(acft) > 1:
            (sure or acft).pop()
        elif len(place) > 40:
            place = _cut(place, 40)
        else:
            break
    quotes: list[str] = []
    for text in heard:
        if room < (40 if quotes else 20):
            break
        quotes.append(f"“{_cut(text, room)}”")
        room -= len(quotes[-1]) + 3
    body = " · ".join(x for x in (what, *quotes, *acft, place, alone, *sure) if x)
    named = [] if mine and mine[0].get("found") else acft[:1]     # (#1463: one found or dropped sends nothing by itself)
    return title, _cut(body, BODY_MAX), _matter(title + alone, " · ".join((what, *named, say["location"])), _news(snips, level))


def _alone(r: dict, busy: bool) -> str:
    """Said while nobody is sent: no call at the airport is being run, and its own event (an alert level's is made queued)
    waits for a person."""
    return "not dispatched" if not busy and r["inc"] in (None, "queued", "pending") else ""


def _drill(r: dict, title: str) -> str:
    return _line(("DRILL: " if r["data"].get("drill") else "") + (f"Ended: {title}" if r["status"] != "open" else title), TITLE_MAX)


def _airport_title(cad, r: dict, level: dict) -> str:
    """The alert level with what it means in the department's own list ("Alert 1 (local standby)")."""
    n = int(level.get("level") or 0)
    if not n:
        return _drill(r, "Aircraft emergency near HPN" if r["source"] == "adsb" else "Airport pre-alert")
    means = re.search(r"\(([^()]+)\)", cad.lists.name_if_any("event_subtypes", airport_codes.get(str(n), "")))
    return _drill(r, f"Airport alert level {n}" + (f" ({_line(means.group(1), 40)})" if means else ""))


def _airport_level(cad, r: dict) -> str:
    """The title of one that can't be read whole: its level, if that can be, from what was declared or its own title."""
    of = r["data"].get("alert_level")
    said = re.match(r"HPN Alert ([123])\b", str(r["title"]))
    for n in (of.get("level") if isinstance(of, dict) else None, said and said.group(1)):
        if str(n) in airport_codes:
            try:
                return _airport_title(cad, r, {"level": n})
            except Exception:  # noqa: BLE001 - its meaning is what can't be read (the fault is told by who asks)
                return _drill(r, f"Airport alert level {n}")
    return _drill(r, "Airport pre-alert")


def airport(cad, now: float, since: float) -> list[Alert]:
    """The airport pre-alerts that are to be told (airport_due, whether or not ntfy took them), with what ntfy says of
    them and, once over, how it ended. What changes in an open one is sent silently and not often (Alert.matter,
    service.py _only_words)."""
    if not cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'airport_alerts'"):
        return []
    due = {r["alert_id"]: r for r in cad.store.q("SELECT alert_id, n, at FROM airport_due WHERE at >= ?", (since,))} \
        if cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'airport_due'") else {}
    rows = cad.store.q("SELECT a.id, a.at, a.source, a.status, a.title, a.confidence, a.note, a.outcome_at, a.data, "
                       "i.status AS inc FROM airport_alerts a LEFT JOIN incidents i ON i.id = a.incident_id "
                       "WHERE a.updated_at >= ?", (since,))
    # a call at the airport being run, linked to it or not (of the last day: on its index, this runs every second)
    busy = bool(rows) and cad.store.one("SELECT 1 AS x FROM incidents INDEXED BY incidents_created WHERE created_at >= ? AND "
                                        "type = 'AIRPORT' AND status = 'active'", (now - 86400,)) is not None
    out = Read()
    for r in rows:
        try:
            a = _airport_alert(cad, r, due.get(r["id"]), busy, out)
        except Exception as e:  # noqa: BLE001 - one bad row never costs another its alert
            out.faults.append(f"airport {r['id']}: {type(e).__name__}")
            continue
        if a is not None:
            out.append(a)
    return out


def _airport_alert(cad, r: dict, told: dict | None, busy: bool, out: Read) -> Alert | None:
    bad = ""
    try:
        data = json.loads(r["data"] or "{}")
        if not isinstance(data, dict):
            raise TypeError
    except (ValueError, TypeError) as e:
        data, bad = {}, type(e).__name__
    if not (told or "pushed" in data) or data.get("alarm_id") is not None:       # (an alarm's own)
        return None
    r = dict(r, data=data)
    if not bad:
        try:
            title, body, matter = _airport_words(cad, r, busy)
        except Exception as e:  # noqa: BLE001 - whatever is in it: told in fewer words, and in Health
            bad = type(e).__name__
    if bad:
        out.faults.append(f"airport {r['id']}: {bad}")
        title, body = _airport_level(cad, r), " · ".join(x for x in ("HPN", _alone(r, busy)) if x)
        matter = _matter(title + body)
    return Alert(f"aircraft:{r['id']}", "aircraft", title, body, float(told["at"] if told else r["at"]), r["status"] != "open",
                 drill=bool(data.get("drill")), born=float(r["at"]), matter=matter, poor=bool(bad),
                 escalation=int(told["n"] if told else 0), raised=float(told["at"] if told else 0))


def radio(cad, now: float, since: float) -> list[Alert]:
    """The radio pre-alerts the policy pushes: sent to the intel topic (pushed_at), or meant to be and not queued
    ("unsent"). The pack's and category's labels, the town and the place; never the transcript, a talker or who it was
    heard from."""
    intel = getattr(cad, "intel", None)
    if intel is None or not cad.store.one("SELECT 1 AS x FROM sqlite_master WHERE name = 'intel_events'"):
        return []
    from sizeup.intel.push import category_label, where_text
    rows = cad.store.q("SELECT id, pack, category, precision, label_full, town, basis, confirmed, pushed_at, "
                       "push_count, first_at, last_at FROM intel_events WHERE pushed_at >= ? OR "
                       "(pushed_at IS NULL AND suppressed = 'unsent' AND last_at >= ?)", (since, since))
    out = []
    for r in rows:
        pack = intel.pack(r["pack"])
        label = pack.label if pack else ""
        cat = category_label((pack.category(r["category"]) if pack else None) or {}, label, r["category"])
        title = " · ".join(x for x in (label, cat, r["town"]) if x)
        ev = SimpleNamespace(**{**r, "confirmed": bool(r["confirmed"])})
        where = where_text(ev) if r["precision"] != "none" else ""
        out.append(Alert(f"radio:{r['id']}", "radio", _line(title, TITLE_MAX),
                         _line(where, BODY_MAX) or "Location not heard", float(r["pushed_at"] or r["last_at"]),
                         born=float(r["first_at"]), escalation=max(0, int(r["push_count"] or 0) - 1),
                         raised=float(r["pushed_at"] or r["last_at"])))
    return out


def moments(cad, alert: str) -> dict | None:
    """When an alert was raised, what it came from was heard (the transmission's end, a ring) and its words were there,
    each None when the hub doesn't know, and until when its alert was held back on purpose (_waits; None: it wasn't). None: no such
    row, or a drill. By the alert's id; only reads (#1764)."""
    kind, _, num = alert.partition(":")
    squawk = num.startswith("squawk-")
    num = int(num.removeprefix("squawk-"))
    one, t, held = cad.store.one, None, None
    if kind == "emergency" or squawk:
        r = one("SELECT created_at AS raised, traffic_id, drill FROM alarms WHERE id = ?", (num,))
        t = None if r is None or squawk else one("SELECT end, text_at FROM radio_traffic WHERE id = ?", (r["traffic_id"],))
    elif kind == "dispatch":
        r = one("SELECT created_at AS raised FROM incidents WHERE id = ?", (num,))
        t = one("SELECT t.end, t.text_at FROM radio_links l JOIN radio_traffic t ON t.id = l.traffic_id "
                "JOIN incidents i ON i.id = l.incident_id WHERE l.incident_id = ? AND l.why = 'page' AND i.source = ? "
                "ORDER BY t.start LIMIT 1", (num, PAGE_SOURCE))
        held = r and _HELD.get((num, float(r["raised"])))
    elif kind == "prealert":
        r = one("SELECT received_at AS raised, at AS end, NULL AS text_at, test AS drill FROM prealerts WHERE id = ?", (num,))
        t = r
    elif kind == "aircraft":
        r = one("SELECT (SELECT MIN(at) FROM airport_due WHERE alert_id = a.id) AS raised, data FROM airport_alerts a "
                "WHERE id = ?", (num,))
        r = r and dict(r, drill=json.loads(r["data"] or "{}").get("drill"))
    else:
        r = one("SELECT pushed_at AS raised, traffic_ids FROM intel_events WHERE id = ?", (num,))
        ids = json.loads(r["traffic_ids"] or "[]") if r else []
        t = one(f"SELECT end, text_at FROM radio_traffic WHERE id IN ({', '.join('?' * len(ids))}) AND text_at <= ? "
                "ORDER BY text_at DESC LIMIT 1", (*ids, r["raised"])) if ids and r["raised"] else None
    if r is None or r.get("drill"):
        return None
    heard = t and t["end"]
    if heard is not None and kind != "prealert":         # a transmission's times are the station's (its row names none)
        heard += float(skew()) if (skew := getattr(cad, "station_skew", None)) is not None else 0.0
    return {"raised": r["raised"], "heard": heard, "text": t and t["text_at"], "held": held}


READERS = (dispatches, prealerts, alarms, airport, radio)


# which readers raise each kind (a row that could not be handled holds their place)
KIND_READERS = {"dispatch": ("dispatches",), "prealert": ("prealerts",), "emergency": ("alarms",),
                "aircraft": ("alarms", "airport"), "radio": ("radio",)}


def current(cad, now: float, since: Callable[[str], float] | None = None,
            readers=None) -> tuple[list[Alert], list[str]]:
    """Every reader's (or only these `readers`') alerts for rows since `since(reader's name)` (the last LOOK_S), and
    what failed: a reader ("name: error class") or one row of it (Read.faults). One never stops another."""
    out: list[Alert] = []
    failed = []
    try:                                # an address reads differently without them: every restart would "change" a call
        t0 = time.monotonic()
        cad.sources.load_streets()
        if (waited := time.monotonic() - t0) > STREETS_WAIT_S:
            cad.log(f"push look: waited {waited:.1f} s for the street lists")
    except Exception as e:  # noqa: BLE001 - the alerts go either way
        failed.append(f"streets: {type(e).__name__}")
    for read in READERS if readers is None else readers:
        try:
            got = read(cad, now, since(read.__name__) if since else now - LOOK_S)
            out += got
            failed += getattr(got, "faults", ())
        except Exception as e:  # noqa: BLE001
            failed.append(f"{read.__name__}: {type(e).__name__}")
    return out, failed
