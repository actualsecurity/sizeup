"""The read resources of /api/v1 (#560, docs/mobile-api.md sections 1.2, 3.2, 8): the snapshot (the screens' first
load), incidents (active and recent, cursor pages), one incident, units and alarms. Read only: nothing here calls a
CAD method that writes, and the API layer never opens a database (everything goes through the Cad's own methods).

Same rules as the console, for the person the device token names (principal.py):
  - a person's role is Settings.standing_readonly(email)["may"] (standing() without person()'s INSERT: a GET never
    writes) (viewer < dispatcher < admin; platform_admin and app_admin both "admin" here, rbac.content_may), as the console's `_may`; every
    read here is the least role, "read", so a viewer gets all of it, and what a role may not see is left out where
    the console leaves it out: premise notes and pre-plan points by category/kind (`for_incident(inc, may)`), another
    P25 system's radio rows unless sourcekeys.may_see_context (the thread's request context is the person's);
  - site documents (admin only in the console) and the radio log itself are not served here at all, nor is anything
    the console's ADMIN_READS keeps to admins; nothing a viewer could not see is built into the shared caches: the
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

from . import paging
from .errors import error
from .limits import Lookups
from .paging import BadRequest
from .rev import rev_of
from .serialize import (RADIO_MAX, alarm, incident_detail, incident_summary, place, place_size_up, radio_rows, size_up,
                        unit, with_rev)

OPEN = ("queued", "pending", "active")
QUERY_MIN, QUERY_MAX = 3, 80         # a place search's text (characters)
PLACES_DEFAULT, PLACES_MAX = 8, 10   # ... and its results
SNAPSHOT_MAX = 200                    # open incidents (rows) in the snapshot: open calls are few, this is a guard
UNITS_DEFAULT, UNITS_MAX = 100, 500  # units (rows) a page by default and at most; a board larger than UNITS_MAX has its
#                                       first UNITS_MAX units in the snapshot and the rest from /units (cursor pages)
LIST_AGE_S = 30.0                     # incidents and units: the longest a list is served without a rebuild (the "closed
#                                       in the last day" window moves with time, a unit's board with a settings edit)
ALARM_AGE_S = 1.0                     # alarms age out by the clock (notices, the just acknowledged): the console's 1 s
REBUILD_FLOOR_S = 1.0                 # the shortest time between two rebuilds of a list, so a burst of writes (a voice
#                                       render, radio rows) costs one rebuild a second, not one per poll (#446)


class Unavailable(Exception):
    """The CAD could not answer (a fault the CAD itself swallowed): 503, never an empty list the app would trust."""


class _Cached:
    """One list, rebuilt when the CAD's change counter moves or it is older than max_age, but never more often than
    every REBUILD_FLOOR_S (the last list is served meanwhile); one rebuild at a time. A failed build is remembered for
    the same floor, so requests waiting on a failing build do not each run it again."""

    def __init__(self, build, max_age: float, clock):
        self.build, self.max_age, self.clock = build, max_age, clock
        self._lock = threading.Lock()
        self._at, self._rev, self._value, self._failed = 0.0, None, None, None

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
        self.lookups = Lookups(self.clock)                      # the limits on looking places up (#1257)

    # -- the cached, role-independent lists ---------------------------------------------------------------------

    def _build_incidents(self) -> list[tuple[tuple, dict]]:
        """[((created_at, id), summary with rev)], newest first: open ones however old, closed ones of the last day."""
        out = [((i["created_at"], i["id"]), with_rev(incident_summary(i))) for i in self._cad.store.incidents()]
        out.sort(key=lambda kv: kv[0], reverse=True)
        return out

    def _build_units(self) -> list[tuple[tuple, dict]]:
        out = [((u.get("sort") or 0, u["id"]), with_rev(unit(u))) for u in self._cad.store.units()]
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

    def incidents_all(self):
        return self._incidents.get(self._cad.store.rev)

    def units_all(self):
        return self._units.get(self._cad.store.rev)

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

    # -- the reads ------------------------------------------------------------------------------------------------

    def snapshot(self, headers) -> tuple:
        incs = [s for _, s in self.incidents_all() if s["status"] in OPEN][:SNAPSHOT_MAX]
        units = [u for _, u in self.units_all()][:UNITS_MAX]
        alarms = self.alarms_all()
        rev = rev_of({"incidents": [i["rev"] for i in incs], "units": [u["rev"] for u in units],
                      "alarms": [a["rev"] for a in alarms]})
        # epoch: the change log's (#561, PR 5): null until there is one
        body = {"incidents": incs, "units": units, "alarms": alarms, "server_time": self.clock(), "epoch": None,
                "rev": rev}
        return paging.answer(headers, body, rev)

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
        items = [s for _, s in page]
        rev = paging.list_rev([s["rev"] for s in items], nxt)
        return paging.answer(headers, {"items": items, "next": nxt, "server_time": self.clock(), "rev": rev}, rev)

    def incident(self, raw_id: str, principal, headers) -> tuple:
        if not re.fullmatch(r"[0-9]{1,12}", raw_id):
            return error(404, "not_found", "no such incident")
        iid = int(raw_id)
        try:
            full = self._cad.store.full(iid)
        except CadError:                                                # "no event N"
            return error(404, "not_found", "no such incident")
        may = self.may(principal)
        with sourcekeys.request_context(principal):                     # a signed-in person: the console's gate
            sees = sourcekeys.may_see_context()
            rows = self._cad.comms.for_incidents([iid], RADIO_MAX)[iid]
            for r in rows:                                              # (a clip check each: at most RADIO_MAX files)
                r["has_audio"] = bool(self._cad.has_clip(r["id"]))
        premise = self._safe(lambda: self._cad.premise.for_incident(full, may))
        preplan = self._safe(lambda: self._cad.preplan.for_incident(full, may))
        body = incident_detail(full, premise, preplan, radio_rows(rows, sees), self.unit_names(),
                               self.alarm_ids(iid))
        body = with_rev(body)
        return paging.answer(headers, {**body, "server_time": self.clock()}, body["rev"])

    def size_up(self, raw_id: str, headers) -> tuple:
        """The same for every role: hydrants, county records and past calls are open to anyone signed in on the console."""
        if not re.fullmatch(r"[0-9]{1,12}", raw_id):
            return error(404, "not_found", "no such incident")
        try:
            inc = self._cad.store.incident(int(raw_id))
        except CadError:                                                # "no event N"
            return error(404, "not_found", "no such incident")
        failed: list[str] = []
        body = with_rev(size_up(inc, self._surroundings(self._cad.surroundings, inc, failed), failed))
        return paging.answer(headers, {**body, "server_time": self.clock()}, body["rev"])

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
                      with_documents: bool = False) -> tuple:
        """A place's notes, points and surroundings; `around` (#1262) and the site `documents` (#1256) as an incident's
        size-up has them, when the hub sends those."""
        pid = paging.one(query, "id")
        p = self._cad.lookup.place_of(pid)
        if p is None:
            return error(404, "not_found", "no such place: search again")
        person = principal.email.lower()
        wait, record = self.lookups.open(person, f"{p['lat']:.5f},{p['lon']:.5f},{p['label'].lower()}")
        if wait:
            if record:
                self._activity(principal, "refused", "App place look-ups: limit reached", ok=False)
            return error(429, "rate_limited", "too many places looked up: try again later", wait)
        if record:
            where = ", ".join(x for x in (p["label"], p["detail"], p["town"]) if x)
            self._activity(principal, "search", f"App look-up: {where}", logged="Looked up a place")
        may, failed = self.may(principal), []
        try:
            inc = self._cad.lookup.subject(p)
        except Exception as e:  # noqa: BLE001 - which building is not known: its notes and calls are not "none"
            self.log(f"api v1: place key: {type(e).__name__}")
            inc = None
        premise = preplan = None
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
        if with_around:                        # the map point and the street are enough for it, keyed or not
            more["around"] = self._part("around", lambda i: self._cad.around.read(i), inc, failed)
        if with_documents:                     # which building's: not known without its key
            if "history" in failed and inc.get("bldg_key") is None:
                more["documents"] = None
                failed.append("documents")
            else:
                more["documents"] = self._part("documents", lambda i: self._documents(i, may), inc, failed)
        body = with_rev(place_size_up(place(p, pid), premise, preplan, parts, failed, more))
        return paging.answer(headers, {**body, "server_time": self.clock()}, body["rev"])

    def _activity(self, principal, kind: str, summary: str, ok: bool = True, logged: str | None = None) -> None:
        """A line in the person's activity (sizeup/cad/activity.py), as a console search has: never in the way of the
        answer, and the hub's log never holds the place."""
        try:
            self._cad.activity.record(principal.email, kind, "GET /api/v1/places/size-up", summary, ok=ok, logged=logged)
        except Exception as e:  # noqa: BLE001
            self.log(f"api v1: look-up not recorded ({type(e).__name__})")

    def units(self, query: dict, headers) -> tuple:
        limit = paging.limit_of(query, UNITS_DEFAULT, UNITS_MAX)
        after = paging.one(query, "after")
        key = paging.decode(after, "units", (int, int)) if after else None
        rows = [(k, u) for k, u in self.units_all() if key is None or k > key]
        page, more = rows[:limit], len(rows) > limit
        nxt = paging.encode("units", list(page[-1][0])) if more else None
        items = [u for _, u in page]
        rev = paging.list_rev([u["rev"] for u in items], nxt)
        return paging.answer(headers, {"items": items, "next": nxt, "server_time": self.clock(), "rev": rev}, rev)

    def alarms(self, headers) -> tuple:
        items = self.alarms_all()
        rev = paging.list_rev([a["rev"] for a in items], None)
        return paging.answer(headers, {"items": items, "next": None, "server_time": self.clock(), "rev": rev}, rev)

    def _safe(self, fn) -> list:
        """What a building's notes/points add (or the names an alarm's line needs) never breaks the call (the console's own rule); a fault is logged by
        class only (a note's text never reaches a log)."""
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            self.log(f"api v1: part of a call: {type(e).__name__}")
            return []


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
    return _serve(ctx, lambda r: r.snapshot(ctx.headers))


def incidents(ctx):
    return _serve(ctx, lambda r: r.incidents(ctx.query, ctx.headers))


def incident(ctx):
    return _serve(ctx, lambda r: r.incident(ctx.params["id"], ctx.principal, ctx.headers))


def size_up_of(ctx):
    return _serve(ctx, lambda r: r.size_up(ctx.params["id"], ctx.headers))


def places(ctx):
    return _serve(ctx, lambda r: r.places(ctx.query, ctx.principal, ctx.headers))


def place_size_up_of(ctx):
    on = ctx.features or {}
    return _serve(ctx, lambda r: r.place_size_up(ctx.query, ctx.principal, ctx.headers, on.get("around") is True,
                                                 on.get("documents") is True))


def units(ctx):
    return _serve(ctx, lambda r: r.units(ctx.query, ctx.headers))


def alarms(ctx):
    return _serve(ctx, lambda r: r.alarms(ctx.headers))
