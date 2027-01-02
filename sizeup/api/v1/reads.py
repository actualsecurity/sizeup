"""The read resources of /api/v1 (#560, docs/mobile-api.md sections 1.2, 3.2, 8): the snapshot (the screens' first
load), incidents (active and recent, cursor pages), one incident, units and alarms. Read only: nothing here calls a
CAD method that writes, and the API layer never opens a database (everything goes through the Cad's own methods).

Same rules as the console, for the person the device token names (principal.py):
  - a person's role is Settings.standing_readonly(email)["may"] (standing() without person()'s INSERT: a GET never
    writes) (viewer < dispatcher < admin; platform_admin and app_admin both "admin" here, rbac.content_may), as the console's `_may`; every
    read here is the least role, "read", so a viewer gets all of it, and what a role may not see is left out where
    the console leaves it out: premise notes and pre-plan points by category/kind (`for_incident(inc, may)`), another
    P25 system's radio rows unless sourcekeys.may_see_context (the thread's request context is the person's);
  - site documents (documents.py, #1256) by the console's rule: an admin-only one to admins; the radio log itself is
    not served here at all, nor is anything the console's ADMIN_READS keeps to admins; nothing a viewer could not see is built into the shared caches: the
    cached objects are the role-independent ones (summaries, units, alarms), the role-dependent parts (premise,
    pre-plan, radio) are built per request, for one incident only.

Cost (#446, the hub is CPU-constrained): the lists come from caches keyed on the CAD's own change counter
(store.rev, bumped on every write) with a maximum age, rebuilt by one thread at a time, so a burst of devices costs
one rebuild, not one per request; every list is bounded (the CAD's own windows: open calls, the last day's closed
ones, the units, 100 alarms) and a page is a slice of the cache. The console's cached state (Cad.state) is not used: it
is built for one shared stream and for the Broadcaster's context, and calling it from a request thread could put that
person's request context into the cache every console client shares."""
from __future__ import annotations

import re
import threading

from sizeup import sourcekeys

from sizeup import rbac
from sizeup.cad.store import CadError         # the CAD's own exception for no such row or a refusal, nothing else

from . import audio, documents, listen, paging, prealerts, rigs
from .errors import error
from .limits import Lookups
from .paging import BadRequest
from .rev import rev_of
from .serialize import (RADIO_MAX, alarm, incident_detail, incident_revs, incident_summary, place, place_size_up,
                        radio_row, radio_rows,
                         sid, site_document, size_up, unit, with_rev)

OPEN = ("queued", "pending", "active")
QUERY_MIN, QUERY_MAX = 3, 80         # a place search's text (characters)
PLACES_DEFAULT, PLACES_MAX = 8, 10   # ... and its results
LOOKING_AT_ONCE = 2                  # places being sized up at once: the app's other request slots stay for the calls
RECORD_LOOKUPS = True                # places looked up are lines in the person's activity; False: none are (not decided yet)
SNAPSHOT_MAX = 200                    # open incidents (rows) in the snapshot: open calls are few, this is a guard
UNITS_DEFAULT, UNITS_MAX = 100, 500  # units (rows) a page by default and at most; a board larger than UNITS_MAX has its
#                                       first UNITS_MAX units in the snapshot and the rest from /units (cursor pages)
LIST_AGE_S = 30.0                     # incidents and units: the longest a list is served without a rebuild (the "closed
#                                       in the last day" window moves with time, a unit's board with a settings edit)
ALARM_AGE_S = 1.0                     # alarms age out by the clock (notices, the just acknowledged): the console's 1 s
REBUILD_FLOOR_S = 1.0                 # the shortest time between two rebuilds of a list, so a burst of writes (a voice
PLACES_AGE_S = 2.0                    # the map's places: a fix moves no counter, so by age
#                                       render, radio rows) costs one rebuild a second, not one per poll (#446)


def _drawn(m: dict) -> dict:
    """`spot`, where the maps draw it (#1661), as the CAD's map worked it out; lat / lon stay the place. No key without
    one: a place that isn't served has none."""
    spot = m.get("spot")
    if not spot or m.get("lat") is None:
        return {}
    return {"spot": {k: spot[k] for k in ("ll", "heading", "on", "off_m", "held", "ahead") if k in spot}}


class Unavailable(Exception):
    """The CAD could not answer (a fault the CAD itself swallowed): 503, never an empty list the app would trust."""


AUDIO_WAIT_S = 600.0          # a radio row with no clip is looked at again this long after it was first seen without one


class _Cached:
    """One list, rebuilt when the CAD's change counter moves or it is older than max_age, but never more often than
    every REBUILD_FLOOR_S (the last list is served meanwhile); one rebuild at a time. A failed build is remembered for
    the same floor, so requests waiting on a failing build do not each run it again."""

    def __init__(self, build, max_age: float, clock):
        self.build, self.max_age, self.clock = build, max_age, clock
        self._lock = threading.Lock()
        self._at, self._rev, self._value, self._failed = 0.0, None, None, None

    def invalidate(self) -> None:
        """The next get() builds afresh, floor or no floor."""
        with self._lock:
            self._value, self._failed = None, None

    def get(self, rev):
        with self._lock:
            now = self.clock()
            if self._failed is not None and now - self._failed[0] < REBUILD_FLOOR_S:
                raise self._failed[1].with_traceback(None)       # the same one: no growing traceback
            if self._value is not None and now - self._at < REBUILD_FLOOR_S:
                return self._value
            if self._value is None or rev != self._rev or now - self._at >= self.max_age:
                try:
                    self._value = self.build()
                except Exception as e:  # noqa: BLE001 - kept for the floor, then raised as it was
                    self._failed = (now, e)
                    raise
                self._failed = None
                self._rev, self._at = rev, now
            return self._value


class Reads:
    """One per Cad: the caches and the reads."""

    def __init__(self, cad, clock=None, log=None):
        # the CAD's own clock: the console's `time`, and what its tests move; log: v1's sink (handler.py), the
        # class of a failure only, never a note's text
        self._cad, self.clock, self.log = cad, clock or cad.clock, log or (lambda msg: None)
        self._incidents = _Cached(self._build_incidents, LIST_AGE_S, self.clock)
        self._units = _Cached(self._build_units, LIST_AGE_S, self.clock)
        self._alarms = _Cached(self._build_alarms, ALARM_AGE_S, self.clock)
        self._pages = documents.Pages()                             # drawn document pages (documents.py)
        self.listens = listen.Listens()                      # the app's live listens (listen.py)
        self.lookups = Lookups(self.clock)                      # the limits on looking places up (#1257)
        self._looking = threading.BoundedSemaphore(LOOKING_AT_ONCE)
        self._places = _Cached(self._build_places, PLACES_AGE_S, self.clock)
        self.prealerts = prealerts.Prealerts(cad, self.clock, self.log)          # pre-alerts (#1461)
        self._prealert_rows = _Cached(lambda: self.prealerts.build()[0], prealerts.LIST_AGE_S, self.clock)
        # what is on the map with no call (#1709, sizeup/cad/mapobjects.py)
        self.map = getattr(cad, "mapobjects", None)
        self._radio: dict[int, tuple] = {}    # call -> (its radio_key, its rows' hash, {id with no audio: first seen so})

    def responders(self):
        """The responder and duty service (#567, sizeup/api/v1/responding.py), or None where it isn't built."""
        return getattr(self._cad, "responders", None)

    def profiles(self):
        """Settings' app_* methods (#1273, sizeup/cad/settings.py), or None with `profiles` off."""
        return self._cad.settings if getattr(self._cad, "profiles", False) else None

    def site(self):
        """Site information (#1327, sizeup/cad/siteinfo.py): its writes are pre-plan points and site documents only."""
        return getattr(self._cad, "siteinfo", None)

    def rigs(self):
        """Rig location from a phone (#1285, sizeup/cad/rigs.py); its writes are its own, never a call or a unit."""
        return getattr(self._cad, "rigs", None)

    def leads(self) -> bool:
        """Whether this is the hub's writer: False for a standby during a handover."""
        return bool(self._cad.may_write())

    # -- the cached, role-independent lists ---------------------------------------------------------------------

    def _build_incidents(self) -> list[tuple[tuple, dict]]:
        """[((created_at, id), summary with rev)], newest first: open ones however old, closed ones of the last day."""
        out = [((i["created_at"], i["id"]), item) for i, (item, _, _) in self.incident_parts()]
        out.sort(key=lambda kv: kv[0], reverse=True)
        return out

    def incident_parts(self) -> list[tuple]:
        """[(store row, incident_revs of it)] for every listed call, for the lists and the change log."""
        rows = self._cad.store.incidents_lean()
        self._cad.notices.decorate(rows)
        self._acknowledged(rows)
        pages = self._calls_pages([i["id"] for i in rows], True) or {}   # (True as _radio_stamp: a signed-in person)
        lists = self._cad.store.lists
        out = [(i, incident_revs(i, self._radio_stamp(i), pages.get(i["id"], []), lists)) for i in rows]
        for iid in set(self._radio) - {i["id"] for i in rows}:
            self._radio.pop(iid, None)
        return out

    def _calls_pages(self, ids: list[int], principal) -> dict | None:
        """{id: the call's pages} (#1271), None when they could not be read: then `pages` is left out, and the calls
        and their change scan go on."""
        try:
            with sourcekeys.request_context(principal):
                return self._cad.sources.call_pages(ids)
        except Exception as e:  # noqa: BLE001 - the class only
            self.log(f"api v1: pages: {type(e).__name__}")
            return None

    def _acknowledged(self, rows: list[dict]) -> None:
        """Puts on each notice who has acknowledged it (#1349; `responders`). Never costs the calls their list."""
        service = self.responders()
        if service is None:
            return
        try:
            got = service.responders.acknowledged([i["id"] for i in rows if i.get("notice")])
        except Exception as e:  # noqa: BLE001 - the class only
            self.log(f"api v1: acknowledged: {type(e).__name__}")
            return
        for i in rows:
            if i["id"] in got:
                i["acknowledged"] = got[i["id"]]

    def _ack_rev(self) -> int:
        service = self.responders()
        return 0 if service is None else service.responders.ack_rev

    def _radio_of(self, iid: int, principal) -> tuple[list[dict], list[dict]]:
        """(the call's radio rows as stored, newest first, with the audio fields; as the detail returns them)."""
        with sourcekeys.request_context(principal):                 # a signed-in person: the console's gate
            sees = sourcekeys.may_see_context()
            rows = self._cad.comms.for_incidents([iid], RADIO_MAX)[iid]
            heard = audio.Heard(self._cad)                          # (only what the person may play, #564)
            for r in rows:                                          # (a clip check each: at most RADIO_MAX files)
                r.update(audio.row_audio(r, heard, self._cad.has_clip))
        return rows, radio_rows(rows, sees)

    def _radio_stamp(self, i: dict) -> str:
        """The hash of the call's radio rows as a signed-in person gets them. Made again only when the call's radio_key
        moved, or a recent row's clip has arrived since."""
        iid, key = i["id"], i.get("radio_key")
        if key is None:
            self._radio.pop(iid, None)
            return ""
        hit, now = self._radio.get(iid), self.clock()
        if hit is None or hit[0] != key or any(self._cad.has_clip(t) for t, seen in hit[2].items()
                                               if now - seen <= AUDIO_WAIT_S):
            rows, shown = self._radio_of(iid, True)                  # (True: a signed-in person, as every app user)
            was = hit[2] if hit else {}               # (however old the row: one from a backlog gets its wait too)
            waiting = {r["id"]: was.get(r["id"], now) for r in rows if not r["has_audio"] and r["channel_key"]}
            hit = self._radio[iid] = (key, rev_of(shown), waiting)
        return hit[1]

    def audio_waited_for(self) -> bool:
        """A listed call has a radio row lately found with no clip: its arrival is no CAD commit, so look again soon."""
        since = self.clock() - AUDIO_WAIT_S
        return any(seen >= since for _, _, waiting in list(self._radio.values()) for seen in list(waiting.values()))

    def _build_units(self) -> list[tuple[tuple, dict]]:
        out = [((u.get("sort") or 0, u["id"]), with_rev(unit(u, self._cad.store.lists)))
               for u in self._cad.store.units()]
        out.sort(key=lambda kv: kv[0])
        return out

    def _build_alarms(self) -> list[dict]:
        st = self._cad.alarms_state()
        if st is None:
            raise Unavailable
        try:                                  # acknowledged is not over: listed until the all clear, or its call closes
            rest = self._cad.alarms.unresolved()
        except Exception as e:  # noqa: BLE001 - a mayday missing from the list would read as over
            raise Unavailable from e
        rows = [(a, name) for key, name in (("open", "open"), ("notices", "notice"), ("recent", "recent"))
                for a in st.get(key) or []]
        seen = {a["id"] for a, _ in rows}
        rows += [(a, "open" if a.get("ack_at") is None else "recent") for a in rest if a["id"] not in seen]
        out = [alarm(a, name) for a, name in rows]
        out.sort(key=lambda a: (a["at"] or 0, a["id"]), reverse=True)
        return [with_rev(a) for a in out]

    def _build_places(self) -> list[dict]:
        """The console map's own markers (Cad.map_places)."""
        out = []
        for m in self._cad.map_places():
            live = m["place"] == "position"
            out.append({"unit_id": str(m["id"]), "name": m["unit"], "lat": m["lat"], "lon": m["lon"], "live": live,
                        "at": m["at"] if live else None, "stale": bool(live and m.get("stale")),
                        "heading": m.get("heading") if live else None,
                        **({"run": True} if m.get("run") else {}), **_drawn(m)})
        out.sort(key=lambda p: (p["name"], p["unit_id"]))
        return out

    def follow(self, email: str) -> tuple | None:
        """(follow.Follow, the signed-in person's id); None without the `response_location` feature."""
        follow = getattr(self._cad, "follow", None)
        row = self._cad.settings.known_person(email) if follow is not None else None
        return None if row is None else (follow, str(row["id"]))

    def rig_places(self, headers) -> tuple:
        items = self._places.get(self._cad.store.state_rev)
        follow = getattr(self._cad, "follow", None)
        more = {} if follow is None else {"people": [                     # (never among the units)
            {**{k: v for k, v in p.items() if k != "spot"}, **_drawn(p)} for p in self._cad.street_people(follow.people())]}
        rev = rev_of([*items, *more.get("people", ())])
        return paging.answer(headers, {"items": items, **more, "server_time": self.clock(), "rev": rev}, rev)

    def lists_changed(self) -> None:
        """The change log is about to announce a call or a unit: as alarms_changed, for their two lists."""
        self._incidents.invalidate()
        self._units.invalidate()

    def alarms_changed(self) -> None:
        """The change log is about to announce an alarm (changelog.py): the app's next GET must not get the list from
        before it."""
        self._alarms.invalidate()

    def prealerts_changed(self) -> None:
        """As alarms_changed, for the pre-alerts."""
        self._prealert_rows.invalidate()

    def _prealerts_all(self) -> prealerts.Listed:
        return self._prealert_rows.get(self.prealerts.rev())

    def prealert_rows(self, principal) -> list[dict]:
        """The pre-alerts this person may see (prealerts.py)."""
        return self.prealerts.rows_for(self._prealerts_all(), lambda: self.standing(principal))

    def incidents_all(self):
        return self._incidents.get((self._cad.store.rev, self._ack_rev()))

    def units_all(self):
        return self._units.get(self._cad.store.rev)

    def manning(self) -> dict:
        """unit id -> who there is for it (#1441), from memory; {} where it isn't built."""
        kept = getattr(self._cad, "manning", None)
        return {} if kept is None else kept.current()

    def alarms_all(self) -> list[dict]:
        return self._alarms.get(self._cad.store.rev)

    # -- the person -----------------------------------------------------------------------------------------------

    def incoming_pages(self):
        """The incoming-page service (sizeup/incoming.py, #1229), None where this hub has no pre-alerts or the button is
        off. The one thing reached through here that writes: the pre-alert's own tables, never a call or a unit."""
        return getattr(getattr(self._cad, "prealert", None), "page", None)

    def standing(self, principal) -> dict | None:
        """The person's standing in Settings, None when there is none to give (not an email). Read only: an unknown
        email is a viewer and is never added to the CAD. The handler asks it before every route that needs a person
        (handler.py)."""
        try:
            return self._cad.settings.standing_readonly(principal.email)
        except CadError:
            return None

    def may(self, principal) -> str:
        """What the content readers call this person, as the console reads it (CadApi._may): viewer | dispatcher |
        admin (platform_admin and app_admin both read as "admin": they know no more tiers, rbac.content_may)."""
        st = self.standing(principal)
        return rbac.content_may(st["may"]) if st else "viewer"

    def unit_names(self) -> frozenset:
        """The board's unit names. None on a fault: a number in an alarm's line is then masked, the call still read."""
        return frozenset(self._safe(lambda: [u["name"] for _, u in self.units_all()]))

    def alarm_ids(self, iid: int) -> list[str]:
        """The radio IDs behind the call's alarms, for alarm_line to leave out."""
        return self._safe(lambda: self._cad.alarms.radio_ids_on(iid))

    def dispatching(self) -> dict | None:
        """Who is dispatching (#1398, automode.said), or None where the CAD has no modes. Never cached: a read made
        because of a switch must not get the mode before it."""
        auto = getattr(self._cad, "auto", None)
        return None if auto is None else auto.said()

    # -- the reads ------------------------------------------------------------------------------------------------

    def snapshot(self, headers, mine=None, manning=None) -> tuple:
        """mine: the optional parts (`my_rig` and `prealerts`, the person's own; `dispatching`), added to the body and to
        its rev."""
        incs = [s for _, s in self.incidents_all() if s["status"] in OPEN][:SNAPSHOT_MAX]
        units = [u for _, u in self.units_all()][:UNITS_MAX]
        units, manned = _with_manning(units, manning)
        quarters = self._quarters()                       # (not part of a unit's or a call's own rev, as manning)
        incs, units = _on_calls(incs, quarters), _with_quarters(units, quarters)
        alarms = self.alarms_all()
        rev = rev_of({"incidents": [i["rev"] for i in incs], "units": [u["rev"] for u in units],
                      "alarms": [a["rev"] for a in alarms], **(mine or {}), **({"manning": manned} if manned else {}),
                      **({"quarters": quarters} if quarters else {})})
        # epoch: the change log's (#561, PR 5): null until there is one
        body = {"incidents": incs, "units": units, "alarms": alarms, "server_time": self.clock(), "epoch": None,
                "rev": rev, **(mine or {})}
        return paging.answer(headers, body, rev)

    def prealert(self, raw_id: str, principal, headers) -> tuple:
        body = self.prealerts.one(raw_id, lambda: self.standing(principal), self._prealerts_all)
        if body is None:
            return error(404, "not_found", "no such pre-alert")
        return paging.answer(headers, {**body, "server_time": self.clock()}, body["rev"])

    def incidents(self, query: dict, headers) -> tuple:
        limit = paging.limit_of(query)
        want = paging.one(query, "state")
        if want not in ("", "open", "recent"):
            raise BadRequest("bad_request", "state: open or recent")
        after = paging.one(query, "after")
        key = paging.decode(after, "incidents", (float, int)) if after else None
        rows = [(k, s) for k, s in self.incidents_all()
                if not want or (s["status"] in OPEN) == (want == "open")]
        if key is not None:
            rows = [(k, s) for k, s in rows if k < key]                 # newest first: what is older than the cursor
        page, more = rows[:limit], len(rows) > limit
        nxt = paging.encode("incidents", list(page[-1][0])) if more else None
        quarters = self._quarters()
        items = _on_calls([s for _, s in page], quarters)
        rev = paging.list_rev([s["rev"] for s in items] + ([rev_of(quarters)] if quarters else []), nxt)
        return paging.answer(headers, {"items": items, "next": nxt, "server_time": self.clock(), "rev": rev}, rev)

    def incident(self, raw_id: str, principal, headers) -> tuple:
        if not re.fullmatch(r"[0-9]{1,12}", raw_id):
            return error(404, "not_found", "no such incident")
        iid = int(raw_id)
        try:
            full = self._cad.store.full(iid)
        except CadError:                                                # "no event N"
            return error(404, "not_found", "no such incident")
        self._cad.notices.decorate([full])
        self._acknowledged([full])
        may = self.may(principal)
        _, radio = self._radio_of(iid, principal)
        premise = self._safe(lambda: self._cad.premise.for_incident(full, may))
        preplan = self._safe(lambda: self._cad.preplan.for_incident(full, may))
        said = self._calls_pages([iid], principal)
        pages = None if said is None else said.get(iid, [])
        body = incident_detail(full, premise, preplan, radio, self.unit_names(),
                               self.alarm_ids(iid), pages, self._cad.store.lists)
        body = with_rev(body)
        quarters = self._quarters()
        etag = rev_of([body["rev"], quarters]) if quarters else body["rev"]
        return paging.answer(headers, {**_on_calls([body], quarters)[0], "server_time": self.clock()}, etag)

    def size_up(self, raw_id: str, principal, headers, with_around: bool = False, with_documents: bool = False,
                placed: bool = False, with_outlines: bool = False) -> tuple:
        """Hydrants, county records and past calls are the same for every role, as anyone signed in sees them on the
        console; the site documents (sent only with the `documents` feature) are by role: admin-only ones to admins."""
        if not re.fullmatch(r"[0-9]{1,12}", raw_id):
            return error(404, "not_found", "no such incident")
        try:
            inc = self._cad.store.incident(int(raw_id))
        except CadError:                                                # "no event N"
            return error(404, "not_found", "no such incident")
        failed: list[str] = []
        parts = self._surroundings(self._cad.surroundings, inc, failed)
        if with_documents:
            parts["documents"] = self._part("documents", lambda i: self._documents(i, self.may(principal), placed), inc, failed)
        body = size_up(inc, parts, failed, self._cad.store.lists)
        if with_around:                                                 # (flag off: the answer as it was)
            body["around"] = self._part("around", self._cad.around.read, inc, failed)
        if with_outlines:                                   # which shapes of the map's outlines the call is at (#1709)
            body["outline_ids"] = self._part("outline_ids", self._cad.footprints.sure_refs, inc, failed)
        body = with_rev(body)
        return paging.answer(headers, {**body, "server_time": self.clock()}, body["rev"])

    def _documents(self, inc: dict, may: str, placed: bool = False) -> list[dict] | None:
        """The building's site documents as the console lists them for this role; None with no document storage."""
        docs = self._cad.preplan_docs
        if docs.store is None:
            return None
        return [site_document(d, documents.drawable(d["mime"]), placed) for d in docs.for_incident(inc, may)]

    def document_file(self, did: str, principal, headers, limits, alive) -> tuple:
        return documents.file(self._cad, self._pages, did, principal, self.may, headers, limits, alive, self.log)

    def document_page(self, did: str, number: str, query: dict, principal, headers, limits, alive) -> tuple:
        return documents.page(self._cad, self._pages, did, number, query, principal, self.may, headers, limits, alive,
                              self.log)

    def _surroundings(self, around, inc: dict, failed: list[str]) -> dict:
        return {name: self._part(name, read, inc, failed) for name, read in
                (("hydrants", around.hydrants), ("building", around.building), ("history", around.history))}

    def _part(self, name: str, read, inc: dict, failed: list[str]):
        """One part of a size-up: None and named in failed when it could not be read."""
        try:
            return read(inc)
        except Exception as e:  # noqa: BLE001 - one part never costs the others; the class only, as every line here
            self.log(f"api v1: size-up {name}: {type(e).__name__}")
            failed.append(name)
            return None

    # -- looking a place up (#1257) -------------------------------------------------------------------------------

    def places(self, query: dict, principal, headers) -> tuple:
        q = " ".join(paging.one(query, "q").split())
        if not QUERY_MIN <= len(q) <= QUERY_MAX:
            raise BadRequest("bad_request", f"q: {QUERY_MIN} to {QUERY_MAX} characters")
        limit = paging.limit_of(query, PLACES_DEFAULT, PLACES_MAX)
        near = _near(paging.one(query, "near"), self._cad.lookup.in_area)
        if wait := self.lookups.search(principal.email.lower()):
            return error(429, "rate_limited", "too many searches: slow down", wait)
        try:
            got = self._cad.lookup.search(q, near, limit)
        except Exception as e:  # noqa: BLE001 - never what was typed, which an exception's message may hold
            self.log(f"api v1: place search: {type(e).__name__}")
            return error(503, "unavailable", "the search failed: try again", 2)
        if got is None:
            return error(503, "unavailable", "the hub cannot search places now", 30)
        found, number_needed = got
        items = [place(p, self._cad.lookup.place_id(p)) for p in found]
        return 200, {"items": items, "number_needed": number_needed, "server_time": self.clock()}

    def place_size_up(self, query: dict, principal, headers, with_around: bool = False,
                      with_documents: bool = False, placed: bool = False, with_outlines: bool = False) -> tuple:
        """A place's notes, points and surroundings; `around` (#1262) and the site `documents` (#1256) as an incident's
        size-up has them, when the hub sends those."""
        pid = paging.one(query, "id")
        p = self._cad.lookup.place_of(pid)
        if p is None:
            return error(404, "not_found", "no such place: search again")
        if not self._looking.acquire(blocking=False):           # nothing counted: it was not looked up
            return error(503, "unavailable", "busy with other look-ups: try again", 1)
        try:
            return self._size_up_place(pid, p, principal, headers, with_around, with_documents, placed, with_outlines)
        finally:
            self._looking.release()

    def _size_up_place(self, pid: str, p: dict, principal, headers, with_around: bool, with_documents: bool,
                       placed: bool, with_outlines: bool = False) -> tuple:
        may, failed = self.may(principal), []
        try:
            inc = self._cad.lookup.subject(p)
        except Exception as e:  # noqa: BLE001 - which building is not known: its notes and calls are not "none"
            self.log(f"api v1: place key: {type(e).__name__}")
            inc = None
        # counted and recorded by what is read: the building; with none, the map point and its street
        person, building = principal.email.lower(), (inc or {}).get("bldg_key") or ""
        read = building or f"{p['lat']:.5f},{p['lon']:.5f}|{(inc or {}).get('addr_street') or ''}"
        wait, record = self.lookups.open(person, read)
        if wait:
            if record:
                self._activity(principal, "refused", "App place look-ups: limit reached", ok=False)
            return error(429, "rate_limited", "too many places looked up: try again later", wait)
        if record:
            where = (building and inc.get("addr_label")) or ", ".join(x for x in (p["label"], p["detail"], p["town"]) if x)
            self._activity(principal, "search", f"App look-up: {where}", logged="Looked up a place")
        premise = preplan = None
        keyed = inc is not None
        if inc is None:
            failed += ["premise", "preplan", "history"]
            inc = {"lat": p["lat"], "lon": p["lon"], "address": p["label"], "place_address": p["detail"]}
            parts = {"history": None, "hydrants": self._part("hydrants", self._cad.lookup.surroundings.hydrants, inc, failed),
                     "building": self._part("building", self._cad.lookup.surroundings.building, inc, failed)}
        else:
            premise = self._part("premise", lambda i: self._cad.premise.for_incident(i, may), inc, failed)
            preplan = self._part("preplan", lambda i: self._cad.preplan.for_incident(i, may), inc, failed)
            parts = self._surroundings(self._cad.lookup.surroundings, inc, failed)
        more = {}
        at_place = getattr(getattr(self._cad, "notices", None), "at_place", None)      # (none: no notices kept up)
        if at_place is not None:
            if not keyed:                                   # which building is not known: nor are its notices
                failed.append("notices")
            elif got := at_place(inc):                      # (as a call there has them; it never raises)
                more["place_notices"] = [{**n, "incident_id": sid(n["incident_id"])} for n in got]
        if with_around:                        # the map point and the street are enough for it, keyed or not
            more["around"] = self._part("around", self._cad.lookup.around, inc, failed)
        if with_documents:                     # which building's: not known without its key
            if "history" in failed and inc.get("bldg_key") is None:
                more["documents"] = None
                failed.append("documents")
            else:
                more["documents"] = self._part("documents", lambda i: self._documents(i, may, placed), inc, failed)
        if with_outlines:                      # which building: not known without its key
            if keyed:
                more["outline_ids"] = self._part("outline_ids", self._cad.footprints.sure_refs, inc, failed)
            else:
                more["outline_ids"] = None
                failed.append("outline_ids")
        body = with_rev(place_size_up(place(p, pid), premise, preplan, parts, failed, more, self._cad.store.lists))
        return paging.answer(headers, {**body, "server_time": self.clock()}, body["rev"])

    def _activity(self, principal, kind: str, summary: str, ok: bool = True, logged: str | None = None) -> None:
        """A line in the person's activity (sizeup/cad/activity.py), as a console search has: never in the way of the
        answer, and the hub's log never holds the place."""
        if not RECORD_LOOKUPS:
            return
        try:
            self._cad.activity.record(principal.email, kind, "GET /api/v1/places/size-up", summary, ok=ok, logged=logged)
        except Exception as e:  # noqa: BLE001
            self.log(f"api v1: look-up not recorded ({type(e).__name__})")

    def units(self, query: dict, headers, manning=None) -> tuple:
        limit = paging.limit_of(query, UNITS_DEFAULT, UNITS_MAX)
        after = paging.one(query, "after")
        key = paging.decode(after, "units", (int, int)) if after else None
        rows = [(k, u) for k, u in self.units_all() if key is None or k > key]
        page, more = rows[:limit], len(rows) > limit
        nxt = paging.encode("units", list(page[-1][0])) if more else None
        items = [u for _, u in page]
        items, manned = _with_manning(items, manning)        # (not part of a unit's own rev: the log's stay as they are)
        quarters = self._quarters()
        items = _with_quarters(items, quarters)
        rev = paging.list_rev([u["rev"] for u in items] + ([rev_of(manned)] if manned else [])
                              + ([rev_of(quarters)] if quarters else []), nxt)
        return paging.answer(headers, {"items": items, "next": nxt, "server_time": self.clock(), "rev": rev}, rev)

    def _quarters(self) -> dict:
        read = getattr(self._cad, "quarters", None)
        return (self._safe(read) or {}) if read else {}

    def alarms(self, headers) -> tuple:
        items = self.alarms_all()
        rev = paging.list_rev([a["rev"] for a in items], None)
        return paging.answer(headers, {"items": items, "next": None, "server_time": self.clock(), "rev": rev}, rev)

    # -- live listening (listen.py) --------------------------------------------------------------------------------
    def listen_open(self, query: dict, principal, alive, features: dict, method: str) -> tuple:
        return self.listens.open(self, self._cad, query, principal, alive, features, method)

    def listen_keep(self, listen_id: str, principal) -> tuple:
        return self.listens.keep(self._cad, listen_id, principal)

    def listen_end(self, listen_id: str, principal) -> tuple:
        return self.listens.end(self._cad, listen_id, principal)

    # -- radio recordings (audio.py) -------------------------------------------------------------------------------

    def channels(self, principal, headers, listening: bool = False, hearing: bool = False) -> tuple:
        return audio.channels(self._cad, principal, headers, self.clock, listening, hearing)

    def recordings(self, key: str, query: dict, principal, headers) -> tuple:
        return audio.recordings(self._cad, key, query, principal, headers, self.clock, radio_row)

    def clip(self, cid: str, query: dict, principal, headers, limits, alive) -> tuple:
        return audio.clip(self._cad, cid, query, principal, headers, limits, alive)

    def _safe(self, fn) -> list:
        """What a building's notes/points add (or the names an alarm's line needs) never breaks the call (the console's own rule); a fault is logged by
        class only (a note's text never reaches a log)."""
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            self.log(f"api v1: part of a call: {type(e).__name__}")
            return []


def _with_manning(units: list[dict], manning: dict | None) -> tuple[list[dict], dict]:
    """(the units with their `manning`, what was added by unit id)."""
    added = {u["id"]: manning[u["id"]] for u in units if u["id"] in manning} if manning else {}
    return ([{**u, "manning": added[u["id"]]} if u["id"] in added else u for u in units] if added else units), added


def _with_quarters(units: list[dict], quarters: dict) -> list[dict]:
    """A list's units with `quarters` where it is known (Cad.quarters; not part of a unit's own rev)."""
    return [{**u, "quarters": quarters[u["id"]]} if u["id"] in quarters else u for u in units] if quarters else units


def _on_calls(incidents: list[dict], quarters: dict) -> list[dict]:
    """As _with_quarters, for the units still on these calls."""
    if not quarters:
        return incidents
    return [{**i, "units": [{**u, "quarters": quarters[u["unit_id"]]}
                            if u["unit_id"] in quarters and u.get("cleared_at") is None else u for u in i["units"]]}
            for i in incidents]


def _manning(ctx, r) -> dict | None:
    if not (ctx.features or {}).get("manning"):
        return None
    try:
        return r.manning()
    except Exception as e:  # noqa: BLE001 - it never costs the units
        r.log(f"api v1: manning: {type(e).__name__}")
        return None


def _near(text: str, in_area):
    """?near=lat,lon, or None."""
    if not text:
        return None
    try:
        lat, lon = (float(x) for x in text.split(","))
    except ValueError:
        raise BadRequest("bad_request", "near: lat,lon") from None
    if not in_area(lat, lon):
        raise BadRequest("bad_request", "near: lat,lon in the area")
    return lat, lon


# -- the route handlers (routes.py) ---------------------------------------------------------------------------------

def _serve(ctx, fn):
    """Run one read (who may: handler.py, before this): no CAD here (a station's page has none): 503; the query wrong:
    400; the CAD's own fault: 503."""
    if ctx.reads is None:
        return error(503, "unavailable", "the CAD is not available here", 5)
    try:
        return fn(ctx.reads)
    except BadRequest as e:
        return error(400, e.code, e.message)
    except Unavailable:
        return error(503, "unavailable", "the CAD could not answer: try again", 2)


def snapshot(ctx):
    def read(r):
        mine = {}
        if (ctx.features or {}).get("rigs") and r.rigs() is not None:
            try:
                mine["my_rig"] = rigs.my_rig(r, ctx.principal)
                if chosen := r.follow(ctx.principal.email):
                    if said := chosen[0].sharing_of(chosen[1], ctx.principal.device):
                        mine["rig_sharing"] = said
            except Exception as e:  # noqa: BLE001 - the rig's part never costs the calls their snapshot
                r.log(f"api v1: my rig: {type(e).__name__}")
        if (ctx.features or {}).get("dispatching"):
            try:
                if (said := r.dispatching()) is not None:
                    mine["dispatching"] = said
            except Exception as e:  # noqa: BLE001 - nor does this
                r.log(f"api v1: dispatching: {type(e).__name__}")
        try:
            mine["prealerts"] = r.prealert_rows(ctx.principal)
        except Exception as e:  # noqa: BLE001 - left out, never an empty list the app would trust
            r.log(f"api v1: pre-alerts: {type(e).__name__}")
        return r.snapshot(ctx.headers, mine, _manning(ctx, r))
    return _serve(ctx, read)


def prealert(ctx):
    return _serve(ctx, lambda r: r.prealert(ctx.params["id"], ctx.principal, ctx.headers))


def incidents(ctx):
    return _serve(ctx, lambda r: r.incidents(ctx.query, ctx.headers))


def incident(ctx):
    return _serve(ctx, lambda r: r.incident(ctx.params["id"], ctx.principal, ctx.headers))


def size_up_of(ctx):
    on = ctx.features or {}
    return _serve(ctx, lambda r: r.size_up(ctx.params["id"], ctx.principal, ctx.headers, on.get("around") is True,
                                           on.get("documents") is True, on.get("site_info") is True,
                                           on.get("map_outlines") is True))


def places(ctx):
    return _serve(ctx, lambda r: r.places(ctx.query, ctx.principal, ctx.headers))


def place_size_up_of(ctx):
    on = ctx.features or {}
    return _serve(ctx, lambda r: r.place_size_up(ctx.query, ctx.principal, ctx.headers, on.get("around") is True,
                                                 on.get("documents") is True, on.get("site_info") is True,
                                           on.get("map_outlines") is True))


def units(ctx):
    return _serve(ctx, lambda r: r.units(ctx.query, ctx.headers, _manning(ctx, r)))


def alarms(ctx):
    return _serve(ctx, lambda r: r.alarms(ctx.headers))


def listen_open(ctx):
    return _serve(ctx, lambda r: r.listen_open(ctx.query, ctx.principal, ctx.alive, ctx.features or {}, ctx.method))


def listen_keep(ctx):
    return _serve(ctx, lambda r: r.listen_keep(ctx.params["listen_id"], ctx.principal))


def listen_end(ctx):
    return _serve(ctx, lambda r: r.listen_end(ctx.params["listen_id"], ctx.principal))


def channels(ctx):
    on = ctx.features or {}
    return _serve(ctx, lambda r: r.channels(ctx.principal, ctx.headers, bool(on.get("listen")),
                                            bool(on.get("listen_clips"))))


def recordings_of(ctx):
    return _serve(ctx, lambda r: r.recordings(ctx.params["key"], ctx.query, ctx.principal, ctx.headers))


def clip_audio(ctx):
    return _serve(ctx, lambda r: r.clip(ctx.params["id"], ctx.query, ctx.principal, ctx.headers, ctx.limits, ctx.alive))



def document_file(ctx):
    return _serve(ctx, lambda r: r.document_file(ctx.params["id"], ctx.principal, ctx.headers, ctx.limits, ctx.alive))


def document_page(ctx):
    return _serve(ctx, lambda r: r.document_page(ctx.params["id"], ctx.params["page"], ctx.query, ctx.principal,
                                                 ctx.headers, ctx.limits, ctx.alive))
