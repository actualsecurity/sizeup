"""Builds the app's sign-in service from the hub's config and objects (sizeup/app.py make_server, #558). The one place
that knows both sides, so the rest of this package never imports the CAD or the hub.

Off (None: /auth/v1 and /.well-known are then not served at all) unless ALL of: this is the hub, `[mobile] enabled`
with "auth" in its `features`, a hub database, Cloudflare Access configured (authorize needs a verified person) and a usable token key in
SIZEUP_MOBILE_TOKEN_KEYS (tokens.py). A missing key is said once in the log and nothing is signed or verified: the
hub fails closed. Building reads nothing from a database and writes nothing.

allow_schemes: accept a custom-scheme redirect too. Only the local development tool under tools/, which serves its own machine,
passes it; a deployed hub takes https app links."""

from __future__ import annotations

import math
import os
import os
import threading
import time
from typing import Callable, Mapping

from sizeup.area_blob import S3AreaBlob
from sizeup.chiefcars import ChiefCars
from sizeup.follow import Follow
from sizeup.manning import Manning
from sizeup.push import service as push_service
from sizeup.responders import CadCalls, CadPeople, CadRigs, Responders

from .auth import AuthConfig, AuthService, Client
from .devices import DeviceDb
from .people import People
from .responding import ResponderService
from .tokens import ENV, Keys


def make_auth(cfg, app, access, switches, log=print, env: Mapping[str, str] | None = None,
              allow_schemes: bool = False) -> AuthService | None:
    if getattr(cfg, "cloud_role", "") != "hub" or not switches.allows("auth"):
        return None
    mdb, cad = getattr(app, "mdb", None), getattr(app, "cad", None)
    if mdb is None or cad is None:
        return None
    if access is None:
        log("mobile sign-in: off: it needs Cloudflare Access ([cloud] access_team and access_aud)")
        return None
    keys = Keys.load(os.environ if env is None else env, log)
    if keys is None:
        log(f"mobile sign-in: off: {ENV} is not set (kid:secret): no token is issued or accepted")
        return None
    config = AuthConfig(
        tuple(Client(i, p, tuple(u)) for i, p, u in cfg.mobile_clients),
        cfg.mobile_apple_team_id,
        tuple(cfg.mobile_apple_bundle_ids),
        cfg.mobile_android_package,
        tuple(cfg.mobile_android_sha256),
    )
    people = People(cad.settings.known_person, lambda: cad.store.rev)

    def activity(email, kind, summary, ip, ua, ok, route, session):
        # the server's log gets the kind only: no email, and no device name (often a person's)
        cad.activity.record(email, kind, route, summary, None, ok, ip, ua, session,
                            logged=f"app sign-in: {kind}", log_who="-")

    svc = AuthService(DeviceDb(mdb, time.time), keys, people, access, config, switches, activity, log,
                      allow_schemes=allow_schemes)
    cad.devices = svc  # Settings > Users: devices (CadApi /api/cad/devices)
    cad.lookup.keys = keys  # a looked-up place's id is signed with them (sizeup/cad/lookup.py)
    app.mobile_prune = svc.tidy  # run by the hub's janitor; it paces itself to once an hour
    cad.settings.on_people_change = svc.people_changed  # deactivated, re-emailed or imported away: revoked at once
    # signed out or revoked: if it was the device chosen for a rig, none is now (#1285); another of theirs: nothing
    svc.add_revoke_hook(lambda d: cad.rigs.free_phone(d.get("email") or "", d.get("id") or ""))
    log(f"mobile sign-in: on (key ids {', '.join(keys.kids())}, {len(config.clients)} app(s))")
    return svc


GONE_FINAL_S = 6 * 86400.0   # gone this long: for good (push forgets such a registration after 7 days)
epoch = time.time            # push's clock
GONE_S = 30.0                # how often the phones SNS has dropped are read (_live)


def _live(auth) -> Callable[[str, float], bool | None]:
    """(device, when it last spoke) -> does what it said still count: True; None: not while SNS has its registration as
    gone; False: not any more. Its sign-in can still refresh (not revoked, signed
    out, idle or run out: asked here, whatever a revoke hook did), and SNS has not since said its registration is gone
    (the app deleted; PushService.gone, read at most every GONE_S)."""
    kept = [-math.inf, {}]

    def live(device: str, said: float) -> bool | None:
        if auth is not None and not auth.session_live(device):
            return False
        if (now := time.monotonic()) - kept[0] >= GONE_S:
            push = push_service.installed()
            kept[:] = now, {} if push is None else push.gone()
        at = kept[1].get(device, -math.inf)
        if at < said:
            return True
        return None if epoch() - at < GONE_FINAL_S else False

    return live


def make_responders(cfg, app, switches, auth=None, log=print) -> ResponderService | None:
    """Responder status and duty (#567) and "in the area" (#1223, #1275): None unless this is the hub with `responders`
    or `area` on. Its thread stops with the app; building it writes nothing."""
    answers, area = switches.allows("responders"), switches.allows("area")
    if getattr(cfg, "cloud_role", "") != "hub" or not (answers or area):
        return None
    mdb, cad = getattr(app, "mdb", None), getattr(app, "cad", None)
    if mdb is None or cad is None:
        return None
    bucket = os.environ.get("SIZEUP_AREA_BUCKET", "").strip()
    calls, fleet = CadCalls(cad.store), CadRigs(cad)

    def district() -> list[dict]:
        """The municipal boundaries, else the fire districts: the module takes the one around our first firehouse."""
        gis = getattr(app, "gis", None)
        for layer in ("municipalities", "fire_districts") if gis is not None else ():
            if shapes := [f["geometry"] for f in gis.features(layer) if f.get("geometry")]:
                return shapes
        return []

    responders = Responders(mdb, CadPeople(cad.store, cad), calls, blob=S3AreaBlob(bucket) if area and bucket else None,
                            places=lambda: cad.firehouses, rigs=CadRigs(cad) if switches.allows("rig_choice") else None,
                            auto=lambda: switches.allows("area") and switches.allows("responders"), district=district,
                            department=lambda since: calls.department(since, [u["id"] for u in fleet.ours()]),
                            back=lambda iid, person, rig: calls.rig_back(iid, person, rig, fleet.ours(), cad.rigs.home_at),
                            live=_live(auth))
    service = ResponderService(responders, cad, lambda: mdb.may_write(), log)
    service.consoled = answers
    service.shows_area = lambda: responders.blob is not None and switches.allows("area")
    cad.responders = service
    if answers and switches.allows("response_location"):        # location from the rig choice (#1380)
        follow = cad.follow = cad.rigs.choice = Follow(responders, cad)
        follow.following = responders.scene = switches.allows("rig_follow")      # in a rig until you aren't (#1401)
        follow.signs = switches.allows("rig_signs")                                              # (#1482)
        follow.district = district
        # an answer puts a unit on the call: a chief's (`chief_cars`, #1422), "Responding with the rig" (`rig_follow`)
        chiefs = switches.allows("chief_cars")
        if chiefs or follow.following:
            service.cars = follow.cars = cad.rigs.car = ChiefCars(responders, cad, follow, log, chiefs=chiefs)
        if follow.following:
            follow.put_on = service.cars.put
        if auth is not None:
            auth.add_revoke_hook(lambda d: follow.device_revoked(d["id"]))
    if answers and switches.allows("manning"):                  # which rigs are manned (#1441): it only informs
        service.manning = cad.manning = Manning(responders, cad, getattr(cad, "follow", None) if
                                                switches.allows("response_location") else None, area=area, log=log)
    if auth is not None and area:
        auth.add_revoke_hook(lambda d: responders.device_revoked(d["id"]))
    threading.Thread(target=service.run, args=(app._stopping,), name="responders", daemon=True).start()
    return service
