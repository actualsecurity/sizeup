"""Roles and tiers (RBAC): who may do what on the hub. Enforced on the server; the page's hiding is cosmetic.

Roles (operators.role), most to least: platform_admin > app_admin > dispatcher > viewer. The legacy "admin" is
platform_admin (the store migrates it; an import or a users write that says "admin" means platform_admin).

Levels a request needs (CadApi.needs): read < active < dispatch < app < platform.
  platform_admin  all five
  app_admin       read, active, dispatch, app   (the department's settings, lists, users below platform)
  dispatcher      read, active, dispatch
  viewer          read                          (an active viewer also gets "active": a vote or a note)
"platform" is the hub itself: push topics and secrets, tokens, AWS spend, retention, logs, station and radio
hardware, import. A route nobody classified is "platform" (deny by default).

SECTION_TIER classifies every POST /api/cad/settings/<section>; a section not in it is "platform". A section that
is mixed is classified by its action or key (section_need). The route-inventory test (tests/test_roles.py) fails
when a section, a WRITES route or a POST path in web/server.py has no explicit tier.
"""
from __future__ import annotations

LEVELS = ("read", "active", "dispatch", "app", "platform")
ROLES = ("platform_admin", "app_admin", "dispatcher", "viewer")
LEGACY_ROLES = {"admin": "platform_admin"}
MAY = {"platform_admin": LEVELS,
       "app_admin": ("read", "active", "dispatch", "app"),
       "dispatcher": ("read", "active", "dispatch"),
       "viewer": ("read",)}
TIER_OF_ROLE = {"platform_admin": "platform", "app_admin": "app", "dispatcher": "dispatch", "viewer": "read"}
TITLE = {"platform": "Platform admins only", "app": "App admins only", "dispatch": "Dispatchers and admins only",
         "active": "Active accounts only", "read": "Signed in only"}


# The phone app's role (#1273): apart from ROLES (website access), so someone who dispatches can also be an officer.
# It gives nothing over the website, and ROLES give no app role. The roles are the admins' list (sizeup/cad/profiles.py);
# what one MAY do is here, by id, and nowhere else: "member" is what every active person may already do in the app
# (read calls, their own status and duty), and an id without an entry has that only, whatever its name. A power for a
# role is added here and checked with app_allows(). An added role's id starts "added-" (profiles.ADDED_ROLE): none
# such is ever listed here.
APP_DEFAULT = "firefighter"           # everyone's until an admin says otherwise; its role can't be removed
APP_MAY = {"firefighter": ("member",), "chauffeur": ("member",), "officer": ("member",)}


def app_allows(st: dict, need: str) -> bool:
    """Whether a person with {active, app_role} may do `need` in the app. Deny by default: a deactivated person, or a
    need their role's id is not listed with."""
    return bool(st.get("active")) and need in APP_MAY.get(st.get("app_role") or APP_DEFAULT, ("member",))


def role_of(v) -> str:
    """A stored or sent role as one of ROLES ("admin" -> platform_admin); anything else comes back unchanged."""
    return LEGACY_ROLES.get(v, v) if isinstance(v, str) else v


def reaches(may: str, need: str) -> bool:
    """Whether someone whose standing is `may` (a role, or "viewer" for a deactivated one) may do what `need` says."""
    return need in MAY.get(role_of(may), ("read",))


def allows(st: dict, need: str) -> bool:
    """Whether a person with the standing `st` (Settings.standing) may do what `need` says: reaches(), and "active" is
    any account that isn't deactivated (or anyone, while there is no admin yet). The console (CadApi.permit) and
    /api/v1 both ask here."""
    if need == "active" and (st["active"] or st.get("bootstrap")):
        return True
    return reaches(st["may"], need)


def tier_of(may: str) -> str:
    return TIER_OF_ROLE.get(role_of(may), "read")


def content_may(may: str) -> str:
    """What the content readers (premise notes, pre-plan, site documents, intel notes, history) call a reader:
    "admin" for both admin roles (it is the department's content, the app tier), else dispatcher | viewer."""
    return "admin" if role_of(may) in ("platform_admin", "app_admin") else may


# A settings section -> the level a write to it needs. "users" is app, but an app admin never touches a platform
# admin (Editor._users_op checks it again from the actor's standing).
SECTION_TIER = {
    # lists and the department's data
    "event_types": "app", "event_subtypes": "app", "dispositions": "app", "received_via": "app",
    "unit_statuses": "app", "location_qualifiers": "app", "notification_kinds": "app",
    "event_class": "app", "notice_choices": "app", "event_notice": "app", "type_subtypes": "app", "geo_town_order": "app", "status_flow": "app",
    "feed_types": "app", "places": "app", "common_places": "app", "local_addresses": "app", "units": "app",
    "department_units": "app", "runcards": "app", "notif_rules": "app",
    # dispatch wording, tones, reminders
    "dispatch": "app", "reminders": "app", "tones": "app",
    # radios: names, folders, views, services, Main, emergencies (the department's view of the radio, not the hardware)
    "radio_emergencies": "app", "radio_folders": "app", "radio_views": "app", "radio_services": "app",
    "radio_main": "app",               # (radio_shorts, the short labels, is edited through radio_folders: no section of its own)
    # system: how the page and the alerts behave
    "alarms": "app", "aircraft_area": "app", "map_display": "app",
    "premise_visibility": "app", "camera_wall": "app", "hydrant_display": "app", "stt_corrections": "app",
    # people (below platform: see _users_op)
    "users": "app",
    "profiles": "app",                 # companies and titles, and whose they are (#1273): a title gives no permission
    "driver_lists": "app",             # the rigs a person drives (#1393): offered to them, no permission
    # the hub itself
    "notify": "platform",              # push topics: a topic's name is its secret
    "alert_mutes": "platform",         # which health alerts are silenced
    "hub_errors": "platform",          # the hub's error-spike alerts
    "intel": "platform",               # Platform > Alerts > Intel: radio pre-alert rules, pushes, caps and the models' spend
    "atc": "platform",                 # Platform > Alerts > Intel: ATC talkers
    "datasources": "platform",         # how often each outside pull runs (editing; reading stays for app admins)
    "audio_retention": "platform",     # how long clips are kept (storage, privacy)
    "transcript_retention": "platform",
    "station_logs": "platform",        # logs into CloudWatch
    "import": "platform",              # replaces everything, users and roles included
    "dongle_swap": "platform",         # receivers
    "squelch": "platform", "signal_metrics": "platform",    # receivers' squelch and signal thresholds
    "channels": "platform",            # record / transcribe / engine per channel: STT spend
    "rig_location": "app",              # whose rig a person's device is, and the switch (#1285)
    "stt": "platform",                 # AWS spend and push; the vocabulary's own action is app (section_need)
}
READ_SECTION_ACTIONS = {("dispatch", "preview")}     # the wording on a sample event: changes nothing
# stt: only the vocabulary phrases are the department's
_STT_APP_ACTIONS = {("set", "vocabulary"), ("reset", "vocabulary")}
# POST /api/talkgroup, /api/talkgroup-group: Main is the department's view; record / tier / transcribe / alerts are
# the receivers' (STT and disk)
BODY_ROUTES = ("/api/talkgroup", "/api/talkgroup-group")
_PLATFORM_FIELDS = ("record", "tier", "transcribe", "alerts")


def section_need(section: str, body: dict | None = None) -> str:
    """The level a POST to /api/cad/settings/<section> needs: SECTION_TIER, "platform" when unknown. stt by key."""
    need = SECTION_TIER.get(section, "platform")
    if not isinstance(body, dict):
        return need
    action, key = body.get("action"), body.get("key")
    if not isinstance(action, str) or not isinstance(key, (str, type(None))):
        return "platform"            # not a shape any op takes (a list, a dict): the higher tier, and the op says 400
    if (section, action) in READ_SECTION_ACTIONS:
        return "read"
    if section == "stt" and (action, key) in _STT_APP_ACTIONS:
        return "app"
    return need


def talkgroup_need(body: dict | None) -> str:
    """Main only is app; any receiver switch, or no body to look at, is platform."""
    if not isinstance(body, dict) or body.get("main") is None:
        return "platform"
    return "platform" if any(body.get(f) is not None for f in _PLATFORM_FIELDS) else "app"


# The GETs above "read" (CadApi.read_refused; web/server.py asks the same for the ones it serves itself): path -> level.
# The rest of the GETs are anyone signed in's. The route-inventory test checks this has the same paths as ADMIN_READS.
READ_TIER = {
    "/api/cad/notify": "platform",             # the push topics' names are secret
    "/api/cad/health": "platform",             # station health: infrastructure
    "/api/cad/health/copies": "platform",      # the stations compared
    "/api/cad/health/carriers": "platform",    # ... and which one each channel is taken from
    "/api/reception": "platform",              # reception tests drive the receivers
    "/api/reception/sample": "platform",
    "/api/cad/perf": "platform",               # the hub's CPU and memory
    "/api/cad/perf/profile": "platform",
    "/api/cad/perf/mem": "platform",
    "/api/cad/search.csv": "app",              # a bulk export of the department's calls
    "/api/cad/preplan.csv": "app",
    "/api/cad/hydrants": "app",
    "/api/cad/hydrants.csv": "app",
    "/api/cad/stt/corrections": "app",
    "/api/cad/stt/corrections.jsonl": "app",
    "/api/cad/area/checks": "app",             # a person's phone's automatic duty checks (#1680)
    "/api/cad/adapter-password": "platform",   # the station adapter's credentials
    "/api/cad/stations": "platform",           # the station link's tokens
    "/api/cad/stt-workers": "platform",        # the GPU workers' tokens
    "/api/cad/tapout": "platform",             # the ring detector's key
    "/api/cad/metrics": "platform",            # the receivers' signal metrics
    "/api/cad/intel": "platform",              # the pre-alert rules (Platform > Alerts > Intel)
    "/api/cad/intel/export.csv": "app",
    "/api/cad/intel/export.jsonl": "app",
}
# GETs that check their own tier (not in READ_TIER): the person's activity (everyone's: platform, one's own: anyone),
# the Logs (platform), the Data sources (app admins and dispatchers read; editing and Refresh now are platform).
OTHER_READ_TIER = {"/api/cad/logs": "platform", "/api/cad/logs/status": "platform",
                   "/api/cad/export/activity.csv": "platform", "/api/cad/activity": "platform (others'; one's own: read)",
                   "/api/cad/datasources": "dispatch", "/api/cad/responders": "active"}
