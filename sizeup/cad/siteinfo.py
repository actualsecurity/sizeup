"""Site information from the app (#1327, docs/mobile-api.md section 5.4): a building's pre-plan points, address notes,
photos and documents at any address, with no call, and adding to them. The rules are the console's own services'
(preplan.py, premise.py, preplan_docs.py); this module decides only who may ask and what the app is told (its routes: sizeup/api/v1/site.py).

Who: every active member reads what the console shows their role. Adding, changing and removing from the app takes "Add
site information" (sizeup/cad/settings.py may_add_site), whatever the role: with it a person changes or removes what they
added, a dispatcher or admin anyone's. The website's own editing is by role and asks nothing here. What a person may not
see does not exist for them.

Never twice: a new item is made under the app's UUID, per person. Never over someone else's change: a change names the
item's version. The sends that write are recorded as the console's are (the Settings audit log, the person's activity)."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import math
import re
import threading

from sizeup import docfiles, rbac
from sizeup.cad import addrkey
from sizeup.cad import buildings
from sizeup.cad import preplan as pp
from sizeup.cad import preplan_docs as pd
from sizeup.cad import atbuilding
from sizeup.cad import premise as pm
from sizeup.cad.store import CadError

MAX_HEADER = 8192                                    # a full note and title, URI-encoded
KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
POINTS_A_BUILDING, DOCS_A_BUILDING = 200, 200
UPLOADS_A_DAY = 100                                  # a person
REFUSED_A_DAY = 30                                   # ... and files that were refused (counted apart, since the start)
POINTS_A_DAY = 200                                   # ... and points added
NOTES_A_BUILDING, NOTES_A_DAY = 200, 200             # address notes: in a building, and added by a person
# a body is waited for this long at most in one read; after UPLOAD_GRACE_S it must have come at UPLOAD_PACE bytes a second
UPLOAD_READ_S, UPLOAD_GRACE_S, UPLOAD_PACE = 30.0, 60.0, 8 * 1024
ID = re.compile(r"[0-9]{1,9}")
SPOT = "point"                                       # the choice "not on the map"


def _choice_id(ref: str | None, bldg_key: str) -> str:
    return "b" + hashlib.sha256(f"{ref}|{bldg_key}".encode()).hexdigest()[:16]
# App uploads arriving at once (each to a file on disk, one a person), and the one that is in memory being checked and
# stored. The console's own two upload slots (preplan_docs.UPLOADS) are never taken.
RECEIVING = 4
PROCESSING = threading.BoundedSemaphore(1)
PROCESS_WAIT_S = 60.0

POINT_ADD = {"kind", "lat", "lon", "site", "label", "note", "level", "priority"}
POINT_CHANGE = {"version", "kind", "lat", "lon", "label", "note", "level", "priority"}
DOC_ADD = {"kind", "title", "site", "floor", "note", "admin_only", "lat", "lon", "heading"}
DOC_CHANGE = {"version", "title", "floor", "note", "admin_only", "lat", "lon", "heading"}
NOTE_ADD = {"category", "text", "priority", "site"}
NOTE_CHANGE = {"version", "category", "text", "priority"}
TEXT = ("kind", "title", "label", "note", "category", "text")


class Refusal(Exception):
    """An answer for the app: its status, code and words (sizeup/api/v1/site.py sends it)."""

    def __init__(self, status: int, code: str, message: str, retry: int | None = None, extra: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry, self.extra = status, code, message, retry, extra


def refusal(e: CadError) -> Refusal:
    """The answer for what the console's services refused."""
    if isinstance(e, pp.Conflict):
        return Refusal(409, "version_conflict", str(e), extra={"version": e.version})
    if isinstance(e, pp.Full):
        return Refusal(409, "site_full", str(e))
    if isinstance(e, pd.Busy):
        return Refusal(503, "busy", str(e), 5)
    if isinstance(e, pd.BadFile):
        return Refusal(422, "bad_file", str(e))
    if str(e).startswith(("Not stored", "Not available")):
        return Refusal(503, "unavailable", str(e), 5)
    return Refusal(400, "bad_request", str(e))


def bad(message: str) -> Refusal:
    return Refusal(400, "bad_request", message)


def not_found() -> Refusal:
    return Refusal(404, "not_found", "no such item")


def checked(body, allowed: set[str]) -> dict:
    """The body as the spec has it: an object with no other key, text as text, numbers as numbers."""
    if not isinstance(body, dict) or set(body) - allowed:
        raise bad("the body: see the schema (no other fields)")
    for k, v in body.items():
        if k in TEXT and not isinstance(v, str):
            raise bad(f"{k}: text")
        if k in ("level", "floor") and not isinstance(v, (str, type(None))):
            raise bad(f"{k}: text")
        if k in ("lat", "lon", "heading") and not (v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))):
            raise bad(f"{k}: a number")
        if k in ("version", "priority") and (not isinstance(v, int) or isinstance(v, bool)):
            raise bad(f"{k}: a whole number")
    if ("lat" in body) != ("lon" in body):
        raise bad("lat and lon go together")
    return body


def _answered(fn):
    @functools.wraps(fn)
    def call(*args, **kw):
        try:
            return fn(*args, **kw)
        except CadError as e:
            raise refusal(e) from None
    return call


class SiteInfo:
    """One per Cad (sizeup/cad/service.py)."""

    upload_read_s, upload_grace_s, upload_pace = UPLOAD_READ_S, UPLOAD_GRACE_S, UPLOAD_PACE

    def __init__(self, cad):
        self.cad = cad
        self._lock = threading.Lock()
        self._receiving: set[str] = set()               # who has an upload arriving
        self._refused: dict[str, list[float]] = {}      # person -> when a file of theirs was refused

    @contextlib.contextmanager
    def receiving(self, email: str):
        """A place for one person's upload while it arrives and is stored; busy when they have one going or all are taken."""
        with self._lock:
            if email in self._receiving or len(self._receiving) >= RECEIVING:
                raise self.busy()
            self._receiving.add(email)
        try:
            yield
        finally:
            with self._lock:
                self._receiving.discard(email)

    @contextlib.contextmanager
    def processing(self):
        """The heavy part, one at a time, after the body is in."""
        if not PROCESSING.acquire(timeout=PROCESS_WAIT_S):
            raise self.busy()
        try:
            yield
        finally:
            PROCESSING.release()

    def log(self, message: str) -> None:
        self.cad.log(message)

    # -- who ----------------------------------------------------------------------------------------------------------------

    def person(self, principal) -> dict:
        st = self.cad.settings.standing_readonly(principal.email)
        editor = rbac.reaches(st["may"], "dispatch")
        return {"email": st["email"], "may": rbac.content_may(st["may"]), "editor": editor,
                "add": self.cad.settings.may_add_site(st["email"])}

    def check_length(self, n: int) -> None:
        if n <= 0:
            raise bad("the file as the body, with its Content-Length")
        if n > pd.MAX_BYTES:
            raise Refusal(413, "body_too_large", f"a file of at most {pd.MAX_BYTES // (1024 * 1024)} MB")

    @staticmethod
    def busy() -> Refusal:
        return Refusal(503, "busy", "another upload is going: send it again", 5)

    @staticmethod
    def stalled() -> Refusal:
        return Refusal(408, "incomplete_body", "the upload stalled: send it again")

    def writer(self, principal, still: bool = True) -> dict:
        who = self.person(principal)
        if not (who["add"] and still):
            raise Refusal(403, "forbidden", "you may not add site information")
        if not self.cad.may_write():
            raise Refusal(503, "updating", "the hub is updating: send it again", 5)
        who["operator"] = self.cad.settings.standing(who["email"])["operator"]
        return who

    # -- the building -------------------------------------------------------------------------------------------------------

    def _here(self, lat, lon) -> tuple[float, float]:
        """A point on the map in our area (cad.lookup.in_area), else 400."""
        try:
            lat, lon = self.cad.preplan._point({"lat": lat, "lon": lon})
        except CadError as e:
            raise bad(str(e)) from None
        if not self.cad.lookup.in_area(lat, lon):
            raise bad("lat, lon: a point in our area")
        return lat, lon

    def _found(self, ref, failed: list[str] | None = None) -> dict:
        """SiteRef's {place} | {lat, lon} -> the building there (buildings.find) and the spot it was asked at."""
        if not isinstance(ref, dict) or set(ref) - {"choice"} not in ({"place"}, {"lat", "lon"}):
            raise bad("site: a place, or lat and lon")
        row = None
        if "place" in ref:
            # (#1257) a place-search result: only place_of reads an id (it checks that this hub gave it out)
            place = self.cad.lookup.place_of(ref["place"] if isinstance(ref["place"], str) else "")
            if place is None:
                raise Refusal(404, "not_found", "no such place: search again")
            k = self.cad.lookup.subject(place)
            row = k if k.get("bldg_key") else None       # the building that address is, as its look-up reads it
            lat, lon = place["lat"], place["lon"]
        else:
            lat, lon = ref["lat"], ref["lon"]
        if row is None:
            lat, lon = self._here(lat, lon)
        try:
            found = buildings.find(self.cad, lat, lon, row)
        except Exception as e:  # noqa: BLE001
            if failed is None:                       # (a write: never filed on a guess)
                raise
            self.log(f"api v1: site building: {type(e).__name__}")
            failed.append("building")
            found = {"match": "none", "outline": None, "ref": None, "bldg_key": row["bldg_key"] if row else "",
                     "addr_key": row["addr_key"] if row else None, "label": row["addr_label"] if row else ""}
        return {**found, "lat": lat, "lon": lon}

    def _successor(self, choice: str, found: dict) -> dict | None:
        """A choice made before our buildings changed (#1181: an addition can wait days on a phone): the building it
        named, when that is still one building (edited, merged into, or back after an undo); None for one that was split
        or retired, or anything else (409: never filed under another)."""
        own = self.cad.own_buildings
        named = [r for r, refs, keys in own.heirs(found["lat"], found["lon"])
                 if any(_choice_id(ref, key) == choice for ref in refs for key in keys)]
        standing = [r for r in named if r["state"] in ("live", "provisional", "retired")]
        if standing:
            if len(standing) != 1 or standing[0]["state"] == "retired":
                return None
            return own.as_found(standing[0], found)
        ref = str(found["ref"] or "")
        if any(r["state"] in ("undone", "released") and own.stood_over(r, ref) for r in named):
            return found
        return None

    @staticmethod
    def _choices(found: dict) -> list[dict]:
        """Where something added here can be filed: the building found, when there is one, or by the spot alone."""
        out = []
        if found["ref"] or found["bldg_key"]:
            out.append({"id": _choice_id(found["ref"], found["bldg_key"]),
                        "label": found["label"] or "Building with no address", "spot": False})
        return [*out, {"id": SPOT, "label": "Not on the map", "spot": True}]

    def _building(self, ref) -> dict:
        """SiteRef -> the context a new item is filed under: the choice it names, else the building found; by its spot
        alone when there is none, or only the nearest one (which may be the neighbour's). spot: filed so; asked: the
        person chose that."""
        found = self._found(ref)
        choices = self._choices(found)
        choice = ref.get("choice")
        if choice is not None and choice not in [c["id"] for c in choices]:
            found = self._successor(str(choice), found)
            if found is None:
                raise Refusal(409, "building_changed", "the building there is not as it was: read it again")
        spot = choice == SPOT or (choice is None and (found["match"] == "nearest" or len(choices) == 1))
        at = {"lat": found["lat"], "lon": found["lon"], "spot": spot, "asked": choice == SPOT}
        if spot:
            return {**at, "bldg_key": "", "addr_key": None, "label": "", "ref": None}
        return {**at, **{k: found[k] for k in ("bldg_key", "addr_key", "label", "ref")}}

    # -- what the app is told -----------------------------------------------------------------------------------------------

    def _kinds(self, who: dict) -> dict:
        visible = self.cad.preplan.visible()
        return {"notes": [{"kind": k, "label": pm.CATEGORIES[k]} for k in self._categories(who)],
                "points": [{"kind": k, "label": v} for k, v in pp.KINDS.items() if pp.may_see(k, who["may"], visible)],
                "documents": [{"kind": k, "label": v} for k, v in pd.KINDS.items()]}

    def _categories(self, who: dict) -> list[str]:
        """The address note categories this person may see (and so use)."""
        visible = self.cad.premise.visible()
        return [c for c in pm.CATEGORIES if pm.may_see(c, who["may"], visible)]

    def offer(self, principal) -> dict:
        """GET /api/v1/me's `site_info`: what this person may add with no place read first. A hint the app keeps: every
        write is checked again (writer)."""
        who = self.person(principal)
        kinds = self._kinds(who) if who["add"] else {"notes": [], "points": [], "documents": []}
        return {"add": who["add"], "note_kinds": kinds["notes"], "point_kinds": kinds["points"],
                "document_kinds": kinds["documents"] if self.cad.preplan_docs.store is not None else []}

    def _mine(self, who: dict, row: dict) -> bool:
        # (an address note's `author` is the name shown; who added it from the app is `app_author`)
        author = row["app_author"] if "app_author" in row else row.get("author")
        return who["add"] and (who["editor"] or author == who["email"])

    def _point(self, who: dict, p: dict, nearby: bool = False) -> dict:
        return {"id": str(p["id"]), "kind": p["kind"], "label": p["label"], "note": p["note"], "lat": p["lat"],
                "lon": p["lon"], "level": p["level"], "priority": p["priority"],
                "review_due": p["review_by"] is not None and p["review_by"] <= self.cad.clock(), "nearby": nearby,
                "version": p["version"], "can_change": self._mine(who, p), "updated_at": p["updated_at"],
                **({"at_address": p["at_address"]} if p.get("at_address") else {})}

    def _note(self, who: dict, n: dict, nearby: bool = False) -> dict:
        now = self.cad.clock()
        out = {"id": str(n["id"]), "category": n["category"], "category_label": pm.CATEGORIES.get(n["category"], "Other"),
               "text": n["text"], "priority": n["priority"],
               "review_due": n["review_at"] is not None and n["review_at"] <= now, "nearby": nearby,
               "version": n["version"], "can_change": self._mine(who, n), "updated_at": n["updated_at"]}
        if n.get("at_address"):
            out["at_address"] = n["at_address"]
        if n["expires_at"] is not None:
            out["expires_at"] = n["expires_at"]
        return out

    def _in_force(self, n: dict) -> bool:
        return n["active"] == 1 and (n["expires_at"] is None or n["expires_at"] > self.cad.clock())

    def _doc(self, who: dict, d: dict) -> dict:
        pdf = d["mime"] == "application/pdf"
        drawable = docfiles.can_plan_images() and (not pdf or docfiles.can_render())
        return {"id": str(d["id"]), "kind": d["kind"], "title": d["title"], "floor": d["floor"], "content_type": d["mime"],
                "bytes": d["bytes"], "pages": d["pages"] or 1, "page_images": drawable,
                "plan_page": d["page"] if pdf else None, "admin_only": bool(d["admin_only"]),
                "nearby": bool(d.get("nearby")), "updated_at": d["updated_at"], "lat": d["at_lat"], "lon": d["at_lon"],
                "heading": d["heading"], "note": d["note"], "version": d["version"], "can_change": self._mine(who, d),
                **({"at_address": d["at_address"]} if d.get("at_address") else {})}

    @_answered
    def get(self, principal, place: str, lat: str, lon: str) -> dict:
        if place and not (lat or lon):
            ref = {"place": place}
        elif lat and lon and not place:
            try:
                ref = {"lat": float(lat), "lon": float(lon)}
            except ValueError:
                raise bad("lat, lon: numbers") from None
        else:
            raise bad("place, or lat and lon")
        failed: list[str] = []
        who, at = self.person(principal), self._found(ref, failed)
        preplan, docs = self.cad.preplan, self.cad.preplan_docs
        points = documents = notes = None
        try:
            premise = self.cad.premise
            rows = pm.rank([n for n in premise._at(at["bldg_key"], at["lat"], at["lon"], atbuilding.pin_alone(at["label"]))
                            if self._in_force(n) and premise.can_see(n, who["may"])])
            notes = [self._note(who, n, not (at["bldg_key"] and self.cad.own_buildings.same(at["bldg_key"], n["bldg_key"]))
                                and not n.get("here"))
                     for n in rows]
        except Exception as e:  # noqa: BLE001 - the other parts still answer
            self.log(f"api v1: site notes: {type(e).__name__}")
            failed.append("notes")
        try:
            rows = preplan.order([p for p in preplan._at(at["bldg_key"], at["lat"], at["lon"], atbuilding.pin_alone(at["label"])) if preplan.can_see(p, who["may"])])
            points = [self._point(who, p, not (at["bldg_key"] and self.cad.own_buildings.same(at["bldg_key"], p["bldg_key"]))
                                  and not p.get("here"))
                      for p in rows]
        except Exception as e:  # noqa: BLE001 - the other part still answers
            self.log(f"api v1: site points: {type(e).__name__}")
            failed.append("points")
        if docs.store is not None:
            try:
                rows = docs.order([d for d in docs._at(at["bldg_key"], at["lat"], at["lon"], atbuilding.pin_alone(at["label"])) if docs.may_see(d, who["may"])])
                documents = [self._doc(who, d) for d in rows]
            except Exception as e:  # noqa: BLE001
                self.log(f"api v1: site documents: {type(e).__name__}")
                failed.append("documents")
        return {"building": {"label": at["label"] or "", "lat": at["lat"], "lon": at["lon"], "match": at["match"],
                             "outline": at["outline"], "choices": self._choices(at)},
                "notes": notes, "points": points, "documents": documents,
                "kinds": self._kinds(who),
                "may": {"add": who["add"], "change_any": who["add"] and who["editor"], "admin_only": who["may"] == "admin"},
                "failed": failed}

    # -- points -------------------------------------------------------------------------------------------------------------

    def _answer(self, item: str, value: dict | None) -> dict:
        return {"result": "removed"} if value is None else {"result": "saved", item: value}

    def _shown_point(self, who: dict, pid: int) -> dict:
        p = self.cad.store.one("SELECT * FROM preplan_points WHERE id = ?", (pid,))
        gone = p is None or not p["active"] or not self.cad.preplan.can_see(p, who["may"])
        return self._answer("point", None if gone else self._point(who, p))

    def _activity(self, who: dict, route: str, said: str) -> None:
        try:
            self.cad.activity.record(who["email"], "action", route, said, logged="action")
        except Exception as e:  # noqa: BLE001 - never in the way of what was done
            self.log(f"api v1: site activity not recorded ({type(e).__name__})")

    @_answered
    def add_point(self, principal, key: str, body) -> dict:
        if not KEY.fullmatch(key):
            raise bad("key: a UUID")
        who = self.writer(principal)
        had = self.cad.store.one("SELECT id FROM preplan_points WHERE author = ? AND client_key = ?", (who["email"], key))
        if had:
            return self._shown_point(who, had["id"])
        body = checked(body, POINT_ADD)
        if "kind" not in body or "lat" not in body:
            raise bad("kind, lat, lon")
        lat, lon = self._here(body["lat"], body["lon"])
        ctx = self._building(body["site"]) if body.get("site") is not None else None
        if ctx and addrkey.meters(ctx["lat"], ctx["lon"], lat, lon) > pd.CORNER_M:
            raise bad(f"lat, lon: within {pd.CORNER_M:.0f} m of the building")
        self._within_the_day(who["email"], "preplan_points", POINTS_A_DAY)
        fields = {k: v for k, v in body.items() if k != "site"}
        filed = None if ctx is None or ctx["spot"] else ctx
        out = self.cad.preplan.create(fields | {
            "_ctx": filed, "link": "call" if filed else "auto", "_may": who["may"],
            "_inside": True, "_spot": bool(ctx and ctx["asked"]),
            "operator": who["operator"], "_author": who["email"], "_key": key, "_limit": POINTS_A_BUILDING,
            "_anchor": (ctx["lat"], ctx["lon"]) if ctx else (lat, lon)})
        pid = out["point"]["id"]
        if not out.get("repeat"):
            self._activity(who, "PUT /api/v1/me/site-points", f"Added pre-plan point {pid} in the app")
        return self._shown_point(who, pid)

    def _own_row(self, who: dict, table: str, raw_id: str, may_see) -> dict:
        """The row this person may change (active or already removed); 404 for one they may not see, 403 for another's."""
        row = self.cad.store.one(f"SELECT * FROM {table} WHERE id = ?", (int(raw_id),)) if ID.fullmatch(raw_id) else None
        if row is None or row["active"] == pd.PENDING or not may_see(row):
            raise not_found()
        if not self._mine(who, row):
            raise Refusal(403, "forbidden", "only what you added")
        return row

    @_answered
    def change_point(self, principal, raw_id: str, body) -> dict:
        who = self.writer(principal)
        row = self._own_row(who, "preplan_points", raw_id, lambda p: self.cad.preplan.can_see(p, who["may"]))
        if not row["active"]:
            raise not_found()
        body = checked(body, POINT_CHANGE)
        if "version" not in body:
            raise bad("version: the item's version")
        if "lat" in body:
            self._here(body["lat"], body["lon"])
        out = self.cad.preplan.edit(row["id"], body | {"_may": who["may"], "operator": who["operator"],
                                                       "_near": pd.CORNER_M, "_limit": POINTS_A_BUILDING})
        if out["changed"]:
            self._activity(who, "PUT /api/v1/me/site/points", f"Changed pre-plan point {row['id']} in the app")
        return self._shown_point(who, row["id"])

    @_answered
    def remove_point(self, principal, raw_id: str, version: int) -> dict:
        who = self.writer(principal)
        if version is None:
            raise bad("version: the item's version")
        row = self._own_row(who, "preplan_points", raw_id, lambda p: self.cad.preplan.can_see(p, who["may"]))
        if not row["active"]:
            if row["updated_by"] != who["operator"]:
                raise not_found()
            return {"result": "removed"}
        self.cad.preplan.edit(row["id"], {"action": "delete", "version": version, "_may": who["may"],
                                          "operator": who["operator"]})
        self._activity(who, "DELETE /api/v1/me/site/points", f"Removed pre-plan point {row['id']} in the app")
        return {"result": "removed"}

    # -- address notes ------------------------------------------------------------------------------------------------------

    def _shown_note(self, who: dict, nid: int) -> dict:
        n = self.cad.store.one("SELECT * FROM premise_notes WHERE id = ?", (nid,))
        gone = n is None or not self._in_force(n) or not self.cad.premise.can_see(n, who["may"])
        return self._answer("note", None if gone else self._note(who, n))

    def _note_fields(self, who: dict, body: dict) -> None:
        """What the console's checks would let through, or would answer by naming categories this person may not see."""
        if "category" in body and body["category"] not in (mine := self._categories(who)):
            raise bad(f"category: one of {', '.join(mine)}")
        if "priority" in body and body["priority"] not in pm.PRIORITIES:
            raise bad("priority: 1 (high), 2 (normal) or 3 (low)")

    @_answered
    def add_note(self, principal, key: str, body) -> dict:
        if not KEY.fullmatch(key):
            raise bad("key: a UUID")
        who = self.writer(principal)
        had = self.cad.store.one("SELECT id FROM premise_notes WHERE app_author = ? AND client_key = ?", (who["email"], key))
        if had:
            return self._shown_note(who, had["id"])
        body = checked(body, NOTE_ADD)
        if not {"category", "text", "site"} <= set(body):
            raise bad("category, text, site")
        self._note_fields(who, body)
        ctx = self._building(body["site"])
        self._within_the_day(who["email"], "premise_notes", NOTES_A_DAY, "app_author")
        out = self.cad.premise.create({k: v for k, v in body.items() if k != "site"} | {
            "_ctx": ctx, "operator": who["operator"], "_author": who["email"], "_key": key, "_limit": NOTES_A_BUILDING})
        nid = out["note"]["id"]
        if not out.get("repeat"):
            self._activity(who, "PUT /api/v1/me/site-notes", f"Added address note {nid} ({body['category']}) in the app")
        return self._shown_note(who, nid)

    def _own_note(self, who: dict, raw_id: str) -> dict:
        return self._own_row(who, "premise_notes", raw_id, lambda n: self.cad.premise.can_see(n, who["may"]))

    @_answered
    def change_note(self, principal, raw_id: str, body) -> dict:
        who = self.writer(principal)
        row = self._own_note(who, raw_id)
        if not self._in_force(row):
            raise not_found()
        body = checked(body, NOTE_CHANGE)
        if "version" not in body:
            raise bad("version: the item's version")
        self._note_fields(who, body)
        out = self.cad.premise.edit(row["id"], body | {"_may": who["may"], "operator": who["operator"]})
        if out["changed"]:
            self._activity(who, "PUT /api/v1/me/site/notes",
                           f"Edited address note {row['id']}: {', '.join(out['changed'])} in the app")
        return self._shown_note(who, row["id"])

    @_answered
    def remove_note(self, principal, raw_id: str, version: int) -> dict:
        """The website's Expire."""
        who = self.writer(principal)
        if version is None:
            raise bad("version: the item's version")
        row = self._own_note(who, raw_id)
        if not row["active"]:
            if row["updated_by"] != who["operator"]:
                raise not_found()
            return {"result": "removed"}
        self.cad.premise.edit(row["id"], {"action": "expire", "version": version, "_may": who["may"],
                                          "operator": who["operator"]})
        self._activity(who, "DELETE /api/v1/me/site/notes", f"Expired address note {row['id']} in the app")
        return {"result": "removed"}

    # -- documents ----------------------------------------------------------------------------------------------------------

    def _shown_doc(self, who: dict, did: int) -> dict:
        d = self.cad.store.one("SELECT * FROM preplan_docs WHERE id = ?", (did,))
        gone = d is None or d["active"] != pd.ACTIVE or not self.cad.preplan_docs.may_see(d, who["may"])
        return self._answer("document", None if gone else self._doc(who, d))

    @_answered
    def before_upload(self, principal, key: str, header: str) -> tuple[dict, dict | None, dict | None]:
        """Everything that can be refused before the file is read: (the person, the upload's details, None), or (the
        person, None, the answer to a send already stored)."""
        who = self.writer(principal)
        if not KEY.fullmatch(key):
            raise bad("key: a UUID")
        docs = self.cad.preplan_docs
        if had := docs.repeat(who["email"], key):
            return who, None, self._shown_doc(who, had["id"])
        if docs.store is None:
            raise Refusal(503, "unavailable", "documents can't be stored now", 60)
        if not header or len(header) > MAX_HEADER:
            raise bad(f"X-Sizeup-Doc: the details, at most {MAX_HEADER} characters")
        try:
            meta = checked(pd.meta_of(header), DOC_ADD)
        except CadError as e:
            raise bad(str(e)) from None
        if not {"kind", "title", "site"} <= set(meta):
            raise bad("kind, title, site")
        if meta.get("admin_only") and who["may"] != "admin":
            raise Refusal(403, "forbidden", "admin only: admins")
        self._within_the_day(who["email"], "preplan_docs", UPLOADS_A_DAY)
        with self._lock:
            refused = self._refused_today(who["email"])
            if len(refused) >= REFUSED_A_DAY:
                raise self._day_over(refused[-REFUSED_A_DAY])
        return who, meta, None

    def _refused_today(self, email: str) -> list[float]:
        since = self.cad.clock() - 86400
        kept = self._refused[email] = [t for t in self._refused.get(email, ()) if t > since]
        return kept

    def _day_over(self, oldest: float) -> Refusal:
        """One more is taken when `oldest` is a day old."""
        return Refusal(429, "daily_limit", "no more today", max(1, math.ceil(oldest + 86400 - self.cad.clock())))

    def _within_the_day(self, email: str, table: str, limit: int, column: str = "author") -> None:
        since = (email, self.cad.clock() - 86400)
        n = self.cad.store.one(f"SELECT COUNT(*) AS n FROM {table} WHERE {column} = ? AND created_at > ?", since)["n"]
        if n >= limit:
            raise self._day_over(self.cad.store.one(f"SELECT created_at FROM {table} WHERE {column} = ? AND created_at > ? "
                                                    "ORDER BY created_at LIMIT 1 OFFSET ?", (*since, n - limit))["created_at"])

    @_answered
    def upload(self, who: dict, key: str, meta: dict, data: bytes) -> dict:
        had = self.cad.store.one("SELECT id FROM preplan_docs WHERE author = ? AND client_key = ? AND active != ?",
                                 (who["email"], key, pd.PENDING))
        if had:                                 # (sent again: answered whatever became of the building since)
            return self._shown_doc(who, had["id"])
        at = self._building(meta["site"])
        body = {k: v for k, v in meta.items() if k not in ("site", "lat", "lon", "heading")}
        if "lat" in meta:
            body.update(at_lat=meta["lat"], at_lon=meta["lon"])
        if "heading" in meta:
            body["heading"] = meta["heading"]
        try:
            self.cad.preplan_docs._place(body, {}, (at["lat"], at["lon"]))       # (before the file is worked on)
            out = self.cad.preplan_docs.upload(body | {
                "_ctx": at, "_inside": True, "_may": who["may"], "operator": who["operator"], "_author": who["email"],
                "_key": key, "_limit": DOCS_A_BUILDING}, data)
        except CadError as e:
            if isinstance(e, pd.BadFile) or str(e).startswith(("at_", "heading", "Within")):
                with self._lock:
                    self._refused_today(who["email"]).append(self.cad.clock())
            raise
        did = out["doc"]["id"]
        if not out.get("repeat"):
            self._activity(who, "PUT /api/v1/me/site-documents", f"Uploaded site doc {did} in the app")
        return self._shown_doc(who, did)

    @_answered
    def change_document(self, principal, raw_id: str, body) -> dict:
        who = self.writer(principal)
        docs = self.cad.preplan_docs
        row = self._own_row(who, "preplan_docs", raw_id, lambda d: docs.may_see(d, who["may"]))
        if row["active"] != pd.ACTIVE:
            raise not_found()
        body = checked(body, DOC_CHANGE)
        if "version" not in body:
            raise bad("version: the item's version")
        if "admin_only" in body and who["may"] != "admin":
            raise Refusal(403, "forbidden", "admin only: admins")
        fields = {("at_" + k if k in ("lat", "lon") else k): v for k, v in body.items()}
        out = docs.edit(row["id"], fields | {"_may": who["may"], "operator": who["operator"]})
        if out["changed"]:
            self._activity(who, "PUT /api/v1/me/site/documents", f"Changed site doc {row['id']} in the app")
        return self._shown_doc(who, row["id"])

    @_answered
    def remove_document(self, principal, raw_id: str, version: int) -> dict:
        who = self.writer(principal)
        if version is None:
            raise bad("version: the item's version")
        docs = self.cad.preplan_docs
        row = self._own_row(who, "preplan_docs", raw_id, lambda d: docs.may_see(d, who["may"]))
        if row["active"] != pd.ACTIVE:
            if row["updated_by"] != who["operator"]:
                raise not_found()
            return {"result": "removed"}
        docs.edit(row["id"], {"action": "delete", "version": version, "_may": who["may"], "operator": who["operator"]})
        self._activity(who, "DELETE /api/v1/me/site/documents", f"Deleted site doc {row['id']} in the app")
        return {"result": "removed"}
