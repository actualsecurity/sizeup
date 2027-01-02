"""The route table of /api/v1: (method, path template, handler, need, flag, role). tests/test_api_v1.py asserts that
the set of (method, path) here equals the spec's `paths` (api/openapi/v1/), both ways, so the served API and the
promised one cannot drift.

need: who may call it. "device" is a signed-in device's token (#558, not built yet: every such route is a 401 until
then, principal.py). "public" answers without a token, and is kept to the design's short list (docs/mobile-api.md
section 3.3, PUBLIC below): it reveals nothing beyond versions.
flag: the feature flag the route needs (switches.FEATURES; "" only for a public route that is served even when mobile
is off, which is meta alone). A route whose flag is off, or any route when [mobile] enabled is false, answers 404 as
if it did not exist.
role: the least `CadApi.needs` level ("read", "dispatch", "app" or "platform", sizeup/rbac.py) the person's console
role must reach (not Settings' person roles: platform_admin, app_admin, dispatcher, viewer); "" for a public route,
which has no person. Enforced by handler.py on every route that isn't public (403; a route that leaves it out is
"platform"), and checked by the route-table tests. The app sees a person as
`may` in /api/cad/whoami's terms (platform_admin | app_admin | dispatcher | viewer) plus `tier`; the legacy `admin`
boolean there is true for a platform admin only."""
from __future__ import annotations

import time
from typing import Callable, NamedTuple

from sizeup import rbac

from . import (API_VERSION, basemap, changes, incoming, layers, mapobjects, outlines, profiles, push, reads, responding, rigs,
               site, stream)

# The oldest app each platform may run (forced upgrades, #566 enforces it). 0.0.0: nothing is refused yet.
MIN_APP = {"ios": "0.0.0", "android": "0.0.0"}

NEEDS = {"public", "device"}
ROLES = {"read", "dispatch", "app", "platform"}
# The only /api/v1 paths that may answer without a token (docs/mobile-api.md section 3.3: with /auth/v1/token,
# /auth/v1/revoke and /.well-known/, which are not under /api/v1).
PUBLIC = {("GET", "/api/v1/meta")}


class Route(NamedTuple):
    method: str
    path: str          # "/api/v1/incidents/{id}": {name} is one path segment
    handler: Callable
    need: str          # one of NEEDS (see above)
    flag: str = ""     # one of switches.FEATURES (see above)
    role: str = ""     # one of ROLES, "" for a public route (see above)
    bucket: str = ""   # a public route's shared rate-limit bucket: "signin" (limits.py), else meta's;
                       # "upload": a PUT whose body the handler reads itself, holding no request slot


class Ctx(NamedTuple):
    """What a handler gets: the request's query (parsed) and headers, the path's {names}, the signed-in device's
    Principal (None on a public route) and the feature flags as they are now."""
    query: dict
    headers: object
    params: dict
    principal: object = None
    features: dict | None = None
    # the read-only facade over the CAD (never the Cad or a CadApi); None where there is no CAD (#560)
    reads: "reads.Reads | None" = None
    limits: object = None             # limits.Limits: a download's own slots (#564)
    method: str = "GET"
    peer: str = ""                              # the client address (Cf-Connecting-Ip behind the tunnel)
    read: Callable | None = None                # read(limit) -> the request body, None when missing or too big: only
                                                # after the request is admitted (the sign-in's POSTs, /auth/v1/token)
    alive: Callable | None = None                 # alive(): the person and device are still good (an answer that stays open)

    changes: object = None       # the change log's Feed (#561), None where there is none
    layers: object = None        # layers.Layers (#565), None where the hub has none
    outlines: object = None      # outlines.Outlines (#1709), None where the hub has no CAD
    map_files: object = None     # basemap.MapFiles (#1709), None where the hub has none


class Raw(NamedTuple):
    """A handler's answer that is not the v1 JSON envelope: the sign-in's redirect, its pages and the OAuth endpoints
    (/auth/v1/*, /.well-known/): (status, Raw(body, content type, headers)). Never cached unless it says so."""
    body: bytes
    ctype: str = "application/json"
    headers: dict | None = None


def meta(ctx: Ctx) -> tuple[int, dict]:
    """GET /api/v1/meta: what the app checks at launch (forced upgrade, feature flags: all off when [mobile] is
    off). epoch is the change log's (#561): null until there is one."""
    return 200, {"api": API_VERSION, "min_app": dict(MIN_APP), "features": dict(ctx.features or {}),
                 "server_time": time.time(), "epoch": None}


def me(ctx: Ctx) -> tuple[int, dict]:
    """GET /api/v1/me (#558): who this device is, as Settings > Users has them right now: the app shows the name and
    hides what the role may not do (role and tier: /api/cad/whoami's `may` and `tier`)."""
    p = ctx.principal
    may = (ctx.reads.standing(p) if ctx.reads is not None else reads.NOBODY)["may"]
    out = {"email": p.email, "name": p.name or p.email, "role": may, "tier": rbac.tier_of(may),
           "device_id": p.device, **_person_id(ctx)}
    site = ctx.reads.site() if ctx.reads is not None and ctx.features.get("site_info") else None
    if site is not None:
        try:
            out["site_info"] = site.offer(p)
        except Exception as e:  # noqa: BLE001 - who this is answers without it
            site.log(f"api v1: me: site_info: {type(e).__name__}")
    settings = ctx.reads.profiles() if ctx.reads is not None and (ctx.features or {}).get("profiles") else None
    if settings is not None:
        out.update(settings.app_role_fields(p.email))
    return 200, out


def _person_id(ctx: Ctx) -> dict:
    """{person_id} with `responders`, so the app finds itself among who acknowledged; {} where there is none to give."""
    service = ctx.reads.responders() if ctx.reads is not None and (ctx.features or {}).get("responders") else None
    if service is None:
        return {}
    try:
        return {"person_id": service.person(ctx.principal.email)}
    except responding.ResponderError:
        return {}


ROUTES: list[Route] = [
    Route("GET", "/api/v1/meta", meta, "public"),
    # the read resources (#560): a signed-in device, the "reads" flag, the least role
    Route("GET", "/api/v1/snapshot", reads.snapshot, "device", "reads", "read"),
    Route("GET", "/api/v1/incidents", reads.incidents, "device", "reads", "read"),
    Route("GET", "/api/v1/incidents/{id}", reads.incident, "device", "reads", "read"),
    Route("GET", "/api/v1/incidents/{id}/size-up", reads.size_up_of, "device", "reads", "read"),
    Route("GET", "/api/v1/places", reads.places, "device", "lookup", "read"),
    Route("GET", "/api/v1/places/size-up", reads.place_size_up_of, "device", "lookup", "read"),
    Route("GET", "/api/v1/units", reads.units, "device", "reads", "read"),
    Route("GET", "/api/v1/alarms", reads.alarms, "device", "reads", "read"),
    Route("GET", "/api/v1/prealerts/{id}", reads.prealert, "device", "reads", "read"),      # (#1461) who sees which: there
    Route("GET", "/api/v1/layers", layers.get_layers, "device", "reads", "read"),       # map layers (#565)
    Route("GET", "/api/v1/layers/{key}", layers.get_layer, "device", "reads", "read"),
    # the map's outlines by tile (#1709): the "map_outlines" flag
    Route("GET", "/api/v1/map/outlines", outlines.get_index, "device", "map_outlines", "read"),
    Route("GET", "/api/v1/map/outlines/all", outlines.get_all, "device", "map_outlines", "read"),
    Route("GET", "/api/v1/map/outlines/{z}/{x}/{y}", outlines.get_tile, "device", "map_outlines", "read"),
    # what is on the map with no call open (#1709, mapobjects.py)
    Route("GET", "/api/v1/map/roads", mapobjects.get_roads, "device", "map_objects", "read"),
    Route("GET", "/api/v1/map/hydrants", mapobjects.get_hydrants, "device", "map_objects", "read"),
    Route("GET", "/api/v1/map/firehouses", mapobjects.get_firehouses, "device", "map_objects", "read"),
    Route("GET", "/api/v1/map/sites", mapobjects.get_sites, "device", "map_objects", "read"),
    # the app's own base map file (#1709)
    Route("GET", "/api/v1/map/base", basemap.get_info, "device", "map_base", "read"),
    Route("GET", "/api/v1/map/base/{version}", basemap.get_file, "device", "map_base", "read"),
    Route("GET", "/api/v1/me", me, "device", "auth", "read"),
    # radio recordings (#564): the "media" flag, off until proven
    Route("GET", "/api/v1/channels", reads.channels, "device", "media", "read"),
    Route("GET", "/api/v1/channels/{key}/recordings", reads.recordings_of, "device", "media", "read"),
    Route("GET", "/api/v1/clips/{id}/audio", reads.clip_audio, "device", "media", "read"),
    Route("GET", "/api/v1/changes", changes.handle, "device", "stream", "read"),
    Route("GET", "/api/v1/stream", stream.handle, "device", "stream", "read"),
    # live listening (#564): reads with a lease; the "listen" flag, off until tried on a phone
    Route("GET", "/api/v1/listen", reads.listen_open, "device", "listen", "read"),
    Route("GET", "/api/v1/listen/{listen_id}/keep", reads.listen_keep, "device", "listen", "read"),
    Route("GET", "/api/v1/listen/{listen_id}/end", reads.listen_end, "device", "listen", "read"),
    # alerts to the app (#563): the token's own phone and person
    Route("GET", "/api/v1/me/push", push.get_push, "device", "push", "read"),
    Route("PUT", "/api/v1/me/push", push.put_push, "device", "push", "read"),
    Route("DELETE", "/api/v1/me/push", push.delete_push, "device", "push", "read"),
    Route("PUT", "/api/v1/me/push-choices", push.put_choices, "device", "push", "read"),
    Route("PUT", "/api/v1/me/push-tests/{key}", push.put_test, "device", "push", "app"),
    # the lock screen card's tokens (docs/mobile-api.md "Lock screen card")
    Route("PUT", "/api/v1/me/card", push.put_card, "device", "live_card", "read"),
    Route("DELETE", "/api/v1/me/card", push.delete_card, "device", "live_card", "read"),
    Route("PUT", "/api/v1/me/card-start", push.put_card_start, "device", "live_card_start", "read"),
    Route("DELETE", "/api/v1/me/card-start", push.delete_card_start, "device", "live_card_start", "read"),
    # how long alerts took to reach the token's own phone (#1431)
    Route("PUT", "/api/v1/me/alert-times", push.put_alert_times, "device", "alert_times", "read"),
    # the incoming-page button (#1229): the role is the floor; who may press is a permission of the person, asked by the
    # raise itself (sizeup/incoming.py)
    Route("GET", "/api/v1/incoming-page", incoming.get_pages, "device", "incoming_page", "read"),
    Route("PUT", "/api/v1/me/incoming-pages/{key}", incoming.put_page, "device", "incoming_page", "read"),
    Route("PUT", "/api/v1/me/incoming-pages/{key}/details", incoming.put_details, "device", "incoming_page", "read"),
    Route("PUT", "/api/v1/me/incoming-pages/{key}/cancellation", incoming.put_cancellation, "device", "incoming_page",
          "read"),
    # responder status and duty (#567): everyone signed in reads, and writes their own only
    Route("GET", "/api/v1/incidents/{id}/responders", responding.get_responders, "device", "responders", "read"),
    Route("PUT", "/api/v1/me/incidents/{id}/response", responding.put_response, "device", "responders", "read"),
    Route("PUT", "/api/v1/me/incidents/{id}/acknowledgement", responding.put_acknowledgement, "device", "responders", "read"),
    Route("GET", "/api/v1/duty", responding.get_duty, "device", "responders", "read"),
    Route("PUT", "/api/v1/me/duty", responding.put_duty, "device", "responders", "read"),
    # in the area (#1223, #1275): the signed-in person's own yes and finding; everyone signed in sees who is in
    Route("GET", "/api/v1/area", responding.get_area, "device", "area", "read"),
    Route("PUT", "/api/v1/me/area/sharing", responding.put_area_sharing, "device", "area", "read"),
    Route("PUT", "/api/v1/me/area", responding.put_area, "device", "area", "read"),
    Route("PUT", "/api/v1/me/area/checks", responding.put_area_checks, "device", "area", "read"),
    # profiles (#1273): one's own, and the company is all that is written
    Route("GET", "/api/v1/me/profile", profiles.get_profile, "device", "profiles", "read"),
    Route("PUT", "/api/v1/me/profile", profiles.put_profile, "device", "profiles", "read"),
    # rig location from a phone (#1285): only the person tied to a unit has anything to write, which cad/rigs.py asks
    Route("PUT", "/api/v1/me/rig/position", rigs.put_position, "device", "rigs", "read"),
    Route("PUT", "/api/v1/me/rig/phone", rigs.put_phone, "device", "rigs", "read"),
    Route("DELETE", "/api/v1/me/rig/phone", rigs.delete_phone, "device", "rigs", "read"),
    Route("GET", "/api/v1/rigs", rigs.get_places, "device", "rigs", "read"),
    # ... and from the rig choice (#1380): the person's yes or no; the rest goes through the two writes above
    Route("PUT", "/api/v1/me/rig/sharing", rigs.put_sharing, "device", "response_location", "read"),
    # site documents (#1256): the "documents" flag, off until proven; the list is in the size-up, with the same flag
    Route("GET", "/api/v1/documents/{id}/file", reads.document_file, "device", "documents", "read"),
    Route("GET", "/api/v1/documents/{id}/pages/{page}", reads.document_page, "device", "documents", "read"),
    # site information (#1327): everyone signed in reads; who may write is asked of the person by the service
    Route("GET", "/api/v1/site", site.get_site, "device", "site_info", "read"),
    Route("PUT", "/api/v1/me/site-points/{key}", site.put_point, "device", "site_info", "read"),
    Route("PUT", "/api/v1/me/site/points/{id}", site.put_point_change, "device", "site_info", "read"),
    Route("DELETE", "/api/v1/me/site/points/{id}", site.delete_point, "device", "site_info", "read"),
    Route("PUT", "/api/v1/me/site-notes/{key}", site.put_note, "device", "site_info", "read"),
    Route("PUT", "/api/v1/me/site/notes/{id}", site.put_note_change, "device", "site_info", "read"),
    Route("DELETE", "/api/v1/me/site/notes/{id}", site.delete_note, "device", "site_info", "read"),
    Route("PUT", "/api/v1/me/site-documents/{key}", site.put_document, "device", "site_info", "read", "upload"),
    Route("PUT", "/api/v1/me/site/documents/{id}", site.put_document_change, "device", "site_info", "read"),
    Route("DELETE", "/api/v1/me/site/documents/{id}", site.delete_document, "device", "site_info", "read"),
]
