"""The tiers (sizeup/rbac.py): platform_admin > app_admin > dispatcher > viewer. Everything here is the server's
answer: the route inventory (no route, settings section or read without an explicit tier), the role x route matrix, the
mixed routes by action, an app admin's escalation attempts, the migration of the old "admin", the platform reads and
/api/v1. Invented people and data only."""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import sizeup.web.server as server_mod
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.reads import Reads
from sizeup.api.v1.routes import ROLES, ROUTES
from sizeup.cad import api as api_mod
from sizeup import rbac
from sizeup.cad.api import ADMIN_READS, WRITES, needs
from sizeup.cad.settings import LIST_SECTIONS, OPERATOR_ROLES, TierRefused
from sizeup.cad.store import Store
from sizeup.cloud.access import Identity
from tests.test_cad import make_cad
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL, api, call, hub, jwks, jwt, keys, people, req  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
ROLE_OF = {CASEY: "platform_admin", AMY: "app_admin", JORDAN: "dispatcher", VAL: "viewer", DEE: "viewer"}   # DEE: deactivated
LEVELS = rbac.LEVELS


def explicit(path: str) -> bool:
    """A WRITES entry names this path (not the default)."""
    return any(rx.fullmatch(path) for rx, _ in WRITES)


def fingerprint(cad):
    return (cad.settings.audit_log(), cad.settings.overrides(), cad.settings.operators(), cad.run_cards(),
            cad.radio_registry()["radios"])


# -- (a) the route inventory ------------------------------------------------------------------------------------

def test_every_settings_section_has_a_tier(api):
    sections = set(api.cad.settings.ops()) | set(LIST_SECTIONS)
    assert sections - set(rbac.SECTION_TIER) == set(), "a settings section with no tier: add it to rbac.SECTION_TIER"
    assert set(rbac.SECTION_TIER) - sections == set(), "a tier for no section"
    assert set(rbac.SECTION_TIER.values()) == {"app", "platform"}
    for sec in sections:                        # whatever the body, a section's need is a real level
        assert needs(f"/api/cad/settings/{sec}", {"action": "set"}) in LEVELS, sec
    assert needs("/api/cad/settings/not_a_section", {"action": "set"}) == "platform"       # unknown: deny by default


def test_every_write_and_read_has_an_explicit_tier():
    assert {need for _, need in WRITES} <= {*LEVELS, "section", "body"}
    assert set(ADMIN_READS) == set(rbac.READ_TIER), "ADMIN_READS and rbac.READ_TIER list different paths"
    assert set(rbac.READ_TIER.values()) <= {"app", "platform"}


def test_every_post_path_in_the_servers_has_an_explicit_tier():
    exempt = {"/api/station/",          # the station's own token (sizeup/cloud/station.py), not a person
              "/api/live/want",         # a listener asking for the live feed (live.py): any signed-in person, no change
              "/api/cad/",              # the generic prefix: the CAD's own routes, each in WRITES (below)
              "/api/incident/"}         # ... /api/incident/<id>/close, in WRITES
    src = (ROOT / "sizeup/web/server.py").read_text()
    region = src[src.index("        def _post(self) -> None:"):src.index("        def _permit_body")]
    paths = set(re.findall(r'"(/api/[^"\s]*)"', region))
    for name in set(re.findall(r"\b([A-Z][A-Z_]*(?:PATH|PASSWORD|DISMISS))\b", region)):
        if isinstance(getattr(server_mod, name, None), str) and getattr(server_mod, name).startswith("/api/"):
            paths.add(getattr(server_mod, name))
    assert {"/api/talkgroup", "/api/mode", "/api/cad/adapter-password", "/api/cad/health/dismiss",
            "/api/cad/perf/mem", "/api/sources/reset"} <= paths                               # the scan found them
    for p in sorted(paths - exempt):
        assert explicit(p), f"POST {p} in web/server.py has no entry in WRITES (it would be platform by default)"
    # and the CAD's own: every literal path api.py's _write serves
    body = Path(api_mod.__file__).read_text()
    write = body[body.index("    def _write(self"):]
    write = write[:write.index("\n    def ", 10)]
    for p in sorted(set(re.findall(r'path == "(/api/[^"]*)"', write))):
        assert explicit(p), f"POST {p} in CadApi._write has no entry in WRITES"


# -- (b) the matrix: every classified write route x every role ----------------------------------------------------

SAMPLES = [                                              # (path, body, the level it needs)
    ("/api/cad/incident", {"type": "STRU"}, "dispatch"),
    ("/api/cad/incident/7", {}, "dispatch"),
    ("/api/cad/incident/7/dispatch", {"unit_ids": []}, "dispatch"),
    ("/api/cad/incident/7/channel", {}, "dispatch"),
    ("/api/cad/incident/7/notif", {}, "dispatch"),
    ("/api/cad/incident/7/still-offline", {}, "dispatch"),
    ("/api/cad/incident/7/hydrants", {}, "app"),
    ("/api/cad/dispatch-mode", {}, "dispatch"),
    ("/api/cad/unit/3/status", {}, "dispatch"),
    ("/api/cad/unit/3/station", {}, "app"),
    ("/api/cad/prealert/3/dismiss", {}, "dispatch"),
    ("/api/cad/airport-alert/3/accept", {}, "dispatch"),
    ("/api/cad/airport-alert/3/aircraft", {"hex": "a00002"}, "dispatch"),
    ("/api/cad/hint/3/accept", {}, "dispatch"),
    ("/api/cad/oos-notice/3/service", {}, "dispatch"),
    ("/api/cad/notice/3/acknowledge", {}, "active"),
    ("/api/cad/intel/3/dismiss", {}, "dispatch"),
    ("/api/cad/intel/3/feedback", {}, "active"),
    ("/api/cad/intel/3/notes", {}, "active"),
    ("/api/cad/intel/3/aircraft", {}, "active"),
    ("/api/cad/intel/notes/3", {}, "active"),
    ("/api/cad/devices", {}, "active"),                       # the app's devices: one's own (#558)
    ("/api/cad/profile", {"company": ""}, "active"),          # one's own company (#1273)
    ("/api/cad/settings/profiles", {"action": "assign"}, "app"),     # companies, titles, app roles
    ("/api/cad/intel/notes/3/done", {}, "app"),
    ("/api/cad/intel/notes/3/alias", {}, "app"),
    ("/api/cad/alarm/3/ack", {}, "dispatch"),
    ("/api/cad/alarm/3/clear", {}, "dispatch"),
    ("/api/cad/possible-mayday/3/dismiss", {}, "dispatch"),
    ("/api/cad/reminders/ack", {}, "dispatch"),
    ("/api/cad/radio-id", {}, "dispatch"),
    ("/api/cad/premise", {}, "dispatch"),
    ("/api/cad/preplan/3", {}, "dispatch"),
    ("/api/cad/buildings/merge", {}, "app"),
    ("/api/cad/preplan/docs/3", {}, "dispatch"),
    ("/api/cad/hydrants", {}, "app"),
    ("/api/cad/hydrants/import", {}, "app"),
    ("/api/cad/streetview/open", {}, "read"),
    ("/api/incident/abc-1/close", {}, "dispatch"),
    ("/api/cad/runcards", {}, "app"),
    ("/api/cad/runcards/delete", {}, "app"),
    ("/api/cad/radios", {}, "app"),
    ("/api/cad/radios/delete", {}, "app"),
    ("/api/cad/radios/range", {}, "app"),
    ("/api/cad/radios/range/delete", {}, "app"),
    ("/api/cad/outside-units", {}, "app"),
    ("/api/cad/datasources/county_layers/refresh", {}, "platform"),
    ("/api/cad/perf/profile", {}, "platform"),
    ("/api/cad/perf/mem", {}, "platform"),
    ("/api/cad/stt/correction/12", {}, "app"),
    ("/api/cad/adapter-password", {}, "platform"),
    ("/api/cad/stations", {}, "platform"),
    ("/api/cad/stt-workers", {}, "platform"),
    ("/api/cad/tapout", {}, "platform"),
    ("/api/cad/health/dismiss", {}, "platform"),
    ("/api/cad/cameras/c1/dvr/pin", {}, "dispatch"),
    ("/api/cad/cameras/c1/dvr/clip", {}, "dispatch"),
    ("/api/cad/attachments/0123456789abcdef/delete", {}, "platform"),
    ("/api/cad/incident/7/audio/delete", {}, "platform"),
    ("/api/talkgroup", {"main": True}, "app"),
    ("/api/talkgroup", {"record": True}, "platform"),
    ("/api/talkgroup-group", {"main": True}, "app"),
    ("/api/talkgroup-group", {"main": True, "record": False}, "platform"),
    ("/api/mode", {}, "platform"),
    ("/api/retranscribe", {}, "platform"),
    ("/api/adsb-receiver", {}, "platform"),
    ("/api/antenna-groups", {}, "platform"),
    ("/api/sdr-replace", {}, "platform"),
    ("/api/airband-ab", {}, "platform"),
    ("/api/reception", {}, "platform"),
    ("/api/sources/reset", {}, "platform"),
    ("/api/station-mode", {}, "platform"),
    ("/api/cad/something-new", {}, "platform"),
] + [(f"/api/cad/settings/{sec}", {"action": "set"}, tier) for sec, tier in rbac.SECTION_TIER.items()] + [
    ("/api/cad/settings/dispatch", {"action": "preview"}, "read"),
    ("/api/cad/settings/stt", {"action": "set", "key": "vocabulary"}, "app"),
    ("/api/cad/settings/stt", {"action": "reset", "key": "vocabulary"}, "app"),
    ("/api/cad/settings/stt", {"action": "push"}, "platform"),
    ("/api/cad/settings/stt", {"action": "set", "key": "aws_monthly_limit_usd"}, "platform"),
    ("/api/cad/settings/stt", {"action": "set", "key": "catchup"}, "platform"),
]


def test_the_read_actions_are_the_same_in_both_tables():
    assert api_mod.READ_ACTIONS == {(f"/api/cad/settings/{sec}", act) for sec, act in rbac.READ_SECTION_ACTIONS}


def test_the_samples_name_every_writes_entry():
    first = {next(i for i, (rx, _) in enumerate(WRITES) if rx.fullmatch(p)) for p, _, _ in SAMPLES if explicit(p)}
    assert first == set(range(len(WRITES))), [WRITES[i][0].pattern for i in set(range(len(WRITES))) - first]
    for p, body, need in SAMPLES:
        assert needs(p, body) == need, (p, body)


@pytest.mark.parametrize("email", [CASEY, AMY, JORDAN, VAL, DEE])
def test_the_matrix_each_role_is_allowed_or_403_by_tier(api, email):
    role = ROLE_OF[email]
    active = email != DEE
    api.cad.devices = object()                               # the app's sign-in on: its route is classified
    for path, body, need in SAMPLES:
        mine = rbac.reaches(role, need) or (need == "active" and active)
        before = api.cad.activity.rows(email, "refused")
        out = api.permit(path, Identity(email=email), body)
        assert (out is None) == mine, (email, path, body, need)
        if not mine:
            assert out[0] == 403
            rows = api.cad.activity.rows(email, "refused")
            assert len(rows) == len(before) + 1                        # logged in their activity, with the level and the role
            shown = "dispatcher, deactivated" if email == DEE else role      # (the activity says the stored role)
            assert f"needs {need}; {shown}" in rows[0]["summary"], rows[0]["summary"]


def test_a_refusal_names_the_tier_and_the_role(api):
    code, out = call(api, "/api/cad/settings/notify", {"action": "set"}, AMY)
    assert (code, out) == (403, {"error": "Platform admins only (you: app_admin)"})
    code, out = call(api, "/api/cad/settings/users", {"action": "add", "name": "Pat"}, JORDAN)
    assert (code, out) == (403, {"error": "App admins only (you: dispatcher)"})
    assert call(api, "/api/cad/settings/users", {"action": "add", "name": "Pat"}, DEE)[1] == {"error": "Account deactivated (ask Casey)"}


def test_every_section_refuses_below_its_tier_and_changes_nothing(api):
    before = fingerprint(api.cad)
    for sec, tier in rbac.SECTION_TIER.items():
        for email in (CASEY, AMY, JORDAN, VAL, DEE):
            reach = rbac.reaches(ROLE_OF[email], tier)
            try:
                code, out = call(api, f"/api/cad/settings/{sec}", {"action": "set", "key": "nope"}, email)
            except Exception:                                     # (reached the section's own op: allowed)
                assert reach, (sec, email)
                continue
            assert (code != 403) == reach, (sec, email, code, out)
    # whatever got in, the refused ones changed nothing: the refusals are all that was added
    assert fingerprint(api.cad)[1:] == before[1:]
    sig = lambda a: [x for x in a if x.get("section") != "users"]       # noqa: E731  (the people's first sign-in rows)
    assert sig(fingerprint(api.cad)[0]) == sig(before[0])


# -- (c) mixed routes by action ----------------------------------------------------------------------------------

def test_stt_is_told_by_its_action_and_key():
    for body, need in (({"action": "set", "key": "vocabulary", "value": []}, "app"), ({"action": "reset", "key": "vocabulary"}, "app"),
                       ({"action": "push"}, "platform"), ({"action": "set", "key": "aws_monthly_limit_usd", "value": 5}, "platform"),
                       ({"action": "set", "key": "aws_context_budget_usd", "value": 5}, "platform"),
                       ({"action": "reset", "key": "aws_monthly_limit_usd"}, "platform"), ({"action": "set"}, "platform"), ({}, "platform")):
        assert needs("/api/cad/settings/stt", body) == need, body
    assert needs("/api/cad/settings/stt") == "platform"                     # no body to look at: the higher


def test_talkgroup_is_told_by_what_it_sets():
    for body, need in (({"tg": 307, "main": True}, "app"), ({"tg": 307, "main": False}, "app"),
                       ({"tg": 307, "main": True, "record": True}, "platform"), ({"tg": 307, "record": True}, "platform"),
                       ({"tg": 307, "main": True, "transcribe": False}, "platform"), ({"tg": 307, "main": True, "alerts": True}, "platform"),
                       ({"tg": 307, "main": True, "tier": "ops"}, "platform"), ({"tg": 307}, "platform"), ({}, "platform"),
                       ({"group": "Fire", "main": True}, "app"), ({"group": "Fire", "record": False}, "platform")):
        assert needs("/api/talkgroup", body) == needs("/api/talkgroup-group", body) == need, body
    assert needs("/api/talkgroup") == "platform"


def test_an_app_admin_runs_the_vocabulary_but_not_the_aws_push_or_limit(api):
    before = api.cad.settings.overrides()
    assert call(api, "/api/cad/settings/stt", {"action": "push"}, AMY)[0] == 403
    assert call(api, "/api/cad/settings/stt", {"action": "set", "key": "aws_monthly_limit_usd", "value": 1}, AMY)[0] == 403
    assert api.cad.settings.overrides() == before
    assert call(api, "/api/cad/settings/stt", {"action": "set", "key": "vocabulary", "value": ["alpha", "bravo"]}, AMY)[0] == 200
    assert api.cad.settings.overrides().get("stt", {}).get("vocabulary") == ["alpha", "bravo"]


def test_the_servers_talkgroup_switches_by_tier(keys, hub):  # noqa: F811
    people(hub.app.cad)
    as_ = lambda email: {"Cf-Access-Jwt-Assertion": jwt(keys[0], email=email)}       # noqa: E731
    for path, body, who, allowed in (("/api/talkgroup", {"tg": 307, "main": True}, AMY, True),
                                     ("/api/talkgroup", {"tg": 307, "record": True}, AMY, False),
                                     ("/api/talkgroup", {"tg": 307, "main": True, "record": True}, AMY, False),
                                     ("/api/talkgroup-group", {"group": "Fire", "main": True}, AMY, True),
                                     ("/api/talkgroup-group", {"group": "Fire", "record": True}, AMY, False),
                                     ("/api/talkgroup", {"tg": 307, "main": True}, JORDAN, False),
                                     ("/api/talkgroup", {"tg": 307, "record": True}, CASEY, True),
                                     ("/api/mode", {"mode": "trunk"}, AMY, False), ("/api/retranscribe", {"all": True}, AMY, False),
                                     ("/api/cad/stations", {"action": "add", "id": "s1"}, AMY, False),
                                     ("/api/cad/settings/import", {"action": "dry_run", "settings": {}}, AMY, False),
                                     ("/api/cad/settings/dispatch", {"action": "set", "key": "speed_mph", "value": 40}, AMY, True)):
        code = req(hub.url + path, "POST", body, as_(who))[0]
        assert (code != 403) == allowed, (path, body, who, code)
    refused = hub.app.cad.activity.rows(AMY, "refused")
    assert any("needs platform; app_admin" in r["summary"] for r in refused)


# -- (d) an app admin's escalation attempts -----------------------------------------------------------------------

def users(api, who, **body):
    return call(api, "/api/cad/settings/users", body, who)


def test_an_app_admin_manages_people_below_platform(api):
    code, out = users(api, AMY, action="add", name="Pat", email="pat@example.org", role="dispatcher")
    assert code == 200 and out["role"] == "dispatcher"
    assert users(api, AMY, action="add", name="Quinn", role="app_admin")[0] == 200
    assert users(api, AMY, action="edit", id=api.ids["Val"], role="dispatcher")[0] == 200
    assert users(api, AMY, action="deactivate", id=api.ids["Jordan"])[0] == 200
    assert users(api, AMY, action="activate", id=api.ids["Dee"])[0] == 200
    assert users(api, AMY, action="edit", id=api.ids["Amy"], role="viewer")[0] == 200            # stepping down: fine


def test_an_app_admin_cant_touch_a_platform_admin_or_grant_the_role(api):
    casey, amy = api.ids["Casey"], api.ids["Amy"]
    before = fingerprint(api.cad)
    attempts = [
        dict(action="edit", id=amy, role="platform_admin"),                      # promote self
        dict(action="edit", id=amy, role="admin"),                               # ... by the old name
        dict(action="edit", id=api.ids["Jordan"], role="platform_admin"),        # promote someone
        dict(action="add", name="Mallory", role="platform_admin"),               # create one
        dict(action="add", name="Mallory", role="admin"),
        dict(action="edit", id=casey, callsign="2398"),                          # edit a platform admin
        dict(action="edit", id=casey, name="Not Casey"),                         # rename
        dict(action="edit", id=casey, email="other@example.org"),                # change their email
        dict(action="edit", id=casey, email=""),
        dict(action="edit", id=casey, role="dispatcher"),                        # demote
        dict(action="edit", id=casey, role="app_admin"),
        dict(action="edit", id=casey, active=False),
        dict(action="deactivate", id=casey),
        dict(action="activate", id=casey),
    ]
    for body in attempts:
        code, out = users(api, AMY, **body)
        assert code == 403, (body, out)
        assert "Platform admins only" in out["error"] and "app_admin" in out["error"], out
    assert fingerprint(api.cad)[1:3] == before[1:3]                              # no override, no operator changed
    assert not [o for o in api.cad.settings.operators() if o["name"] == "Mallory"]
    assert [a["name"] for a in api.cad.settings.admins()] == ["Casey"]
    # each refusal is in Amy's activity with the level and the role
    rows = api.cad.activity.rows(AMY, "refused")
    assert len(rows) == len(attempts) and all("needs platform; app_admin" in r["summary"] for r in rows)
    # a platform admin does the same things
    assert users(api, CASEY, action="edit", id=amy, role="platform_admin")[0] == 200
    assert users(api, CASEY, action="add", name="Pat", role="platform_admin")[0] == 200


def test_the_other_roles_cant_manage_users_at_all(api):
    for who in (JORDAN, VAL, DEE):
        assert users(api, who, action="add", name="Pat")[0] == 403
        assert users(api, who, action="edit", id=api.ids["Val"], role="dispatcher")[0] == 403
    assert not [o for o in api.cad.settings.operators() if o["name"] == "Pat"]


def test_an_app_admin_cant_import_or_use_the_bulk_paths(api):
    data = json.loads(json.dumps(api.cad.settings_export()))
    for o in data["operators"]:
        if o["name"] == "Amy":
            o["role"] = "platform_admin"                                         # the file that would promote her
    before = fingerprint(api.cad)
    for body in ({"action": "dry_run", "settings": data}, {"action": "apply", "settings": data}):
        code, out = call(api, "/api/cad/settings/import", body, AMY)
        assert code == 403 and "Platform admins only" in out["error"], body
    for path, body in (("/api/cad/settings/channels", {"action": "set_many", "keys": ["FG1"], "record": True}),
                       ("/api/cad/settings/channels", {"action": "set", "key": "FG1", "transcribe": False}),
                       ("/api/cad/settings/notify", {"action": "set"}), ("/api/cad/settings/audio_retention", {"action": "set"}),
                       ("/api/cad/settings/alert_mutes", {"action": "mute", "key": "x"}),
                       ("/api/cad/settings/datasources", {"action": "reset"}), ("/api/cad/settings/squelch", {"action": "reset"})):
        assert call(api, path, body, AMY)[0] == 403, path
    assert fingerprint(api.cad)[1:] == before[1:]
    assert api.cad.settings.standing(AMY)["role"] == "app_admin"


def test_the_write_checks_the_actor_again_not_only_permit(api):
    """Defence in depth: a code path that skips CadApi.permit still can't escalate."""
    s, casey = api.cad.settings, api.ids["Casey"]
    for actor in ("app_admin", "dispatcher", "viewer"):
        with pytest.raises(TierRefused):
            s.post("import", {"action": "dry_run", "settings": {}}, actor=actor)
    with pytest.raises(TierRefused):
        s.post("notify", {"action": "set"}, actor="app_admin")
    with pytest.raises(TierRefused):
        s.post("users", {"action": "add", "name": "Pat"}, actor="dispatcher")
    for body in ({"action": "edit", "id": casey, "callsign": "x"}, {"action": "deactivate", "id": casey},
                 {"action": "add", "name": "Mallory", "role": "platform_admin"},
                 {"action": "edit", "id": api.ids["Amy"], "role": "platform_admin"}):
        with pytest.raises(TierRefused):
            s._users_op(body["action"], body, "Amy", True, "app_admin")
        with pytest.raises(TierRefused):
            s.post("users", body, True, actor="app_admin")
    # actor None: roles aren't enforced (all-in-one, the bootstrap's callers): as before; a platform admin: everything
    s._users_op("add", {"name": "Pat", "role": "platform_admin"}, "Casey", True, "platform_admin")
    s._users_op("add", {"name": "Sam", "role": "platform_admin"}, "x", False, None)
    assert {o["name"] for o in s.operators() if o["role"] == "platform_admin"} >= {"Pat", "Sam"}
    assert s._users_op("edit", {"id": api.ids["Val"], "role": "dispatcher"}, "Amy", True, "app_admin")["role"] == "dispatcher"


def test_role_changes_to_or_from_platform_admin_have_their_own_audit_entry(api):
    assert users(api, CASEY, action="edit", id=api.ids["Jordan"], role="platform_admin")[0] == 200
    assert users(api, CASEY, action="edit", id=api.ids["Jordan"], role="app_admin")[0] == 200
    assert users(api, CASEY, action="edit", id=api.ids["Val"], role="dispatcher")[0] == 200        # no such entry
    assert users(api, CASEY, action="add", name="Pat", role="platform_admin")[0] == 200
    rows = [r for r in api.cad.settings.audit_log("users") if "(platform_admin)" in r["key"]]
    assert [(r["key"], r["old"], r["new"]) for r in rows if r["key"].startswith("Jordan")] == [
        ("Jordan (platform_admin)", "platform_admin", "app_admin"), ("Jordan (platform_admin)", "dispatcher", "platform_admin")]
    assert any(r["key"] == "Pat (platform_admin)" and r["new"] == "granted" for r in rows)
    assert not [r for r in rows if r["key"].startswith("Val")]


# -- (e) the last platform admin and the bootstrap ----------------------------------------------------------------

def test_only_a_platform_admin_counts_for_the_bootstrap_and_the_last_admin_guard(tmp_path):
    api = people_api(tmp_path, admin=False)                     # an app admin (Amy) and nobody above her
    st = api.cad.settings.standing(AMY)
    assert (st["bootstrap"], st["may"], st["role"]) == (True, "platform_admin", "app_admin")      # anyone may, as before
    assert users(api, JORDAN, action="edit", id=api.ids["Jordan"], role="platform_admin")[0] == 200   # the first one: anyone
    st = api.cad.settings.standing(AMY)
    assert (st["bootstrap"], st["may"]) == (False, "app_admin")
    # the last platform admin can't step down to app_admin, nor be deactivated, nor imported away (app admins don't count)
    for body in (dict(action="edit", id=api.ids["Jordan"], role="app_admin"), dict(action="deactivate", id=api.ids["Jordan"])):
        code, out = users(api, JORDAN, **body)
        assert code == 409 and "last admin" in out["error"], body
    data = json.loads(json.dumps(api.cad.settings_export()))
    for o in data["operators"]:
        o["role"] = "app_admin" if o["name"] == "Jordan" else o["role"]
    code, out = call(api, "/api/cad/settings/import", {"action": "apply", "settings": data}, JORDAN)
    assert code == 409 and "no active admin" in out["error"]


def people_api(tmp_path, admin=True):
    from sizeup.cad.api import CadApi
    a = CadApi(make_cad(tmp_path))
    a.cad.log = lambda m: None
    a.ids = people(a.cad, admin=admin)
    return a


# -- (f) migration and the legacy name ----------------------------------------------------------------------------

def test_the_store_turns_admin_into_platform_admin_once(tmp_path):
    path = tmp_path / "legacy.sqlite"
    s = Store(str(path))
    now = s.clock()
    for i, role in enumerate(("admin", "dispatcher", "admin", "viewer")):
        s.db.execute("INSERT INTO operators (name, role, active, created_at, updated_at, email) VALUES (?, ?, 1, ?, ?, ?)",
                     (f"P{i}", role, now, now, f"p{i}@example.org"))
    s.db.close()
    s = Store(str(path))
    assert [o["role"] for o in s.q("SELECT role FROM operators ORDER BY id")] == ["platform_admin", "dispatcher", "platform_admin", "viewer"]
    assert any("admin -> platform_admin" in m for m in s.migrated)
    s.db.close()
    again = Store(str(path))                                                       # idempotent: nothing to move
    assert not any("platform_admin" in m for m in again.migrated)
    assert [o["role"] for o in again.q("SELECT role FROM operators ORDER BY id")] == ["platform_admin", "dispatcher", "platform_admin", "viewer"]


def test_an_old_admin_row_still_stands_as_platform_admin(tmp_path):
    api = people_api(tmp_path)
    api.cad.store.db.execute("UPDATE operators SET role = 'admin' WHERE name = 'Casey'")       # a replica not yet migrated
    st = api.cad.settings.standing(CASEY)
    assert (st["role"], st["may"], st["bootstrap"]) == ("platform_admin", "platform_admin", False)
    assert api.cad.settings.admins()[0]["name"] == "Casey"
    assert call(api, "/api/cad/settings/import", {"action": "dry_run", "settings": api.cad.settings_export()}, CASEY)[0] == 200


def test_the_legacy_name_in_a_users_write_or_an_import_is_platform_admin(api):
    out = users(api, CASEY, action="add", name="Pat", role="admin")[1]
    assert out["role"] == "platform_admin"
    exp = json.loads(json.dumps(api.cad.settings_export()))
    assert {o["role"] for o in exp["operators"]} <= set(OPERATOR_ROLES)              # the export writes the new names
    assert "admin" not in {o["role"] for o in exp["operators"]}
    for o in exp["operators"]:                                                       # a file from before the tiers
        if o["name"] == "Casey":
            o["role"] = "admin"
        if o["name"] == "Amy":
            o["role"] = "dispatcher"
    code, out = call(api, "/api/cad/settings/import", {"action": "dry_run", "settings": exp}, CASEY)
    assert code == 200 and [c["new"]["role"] for c in out["changes"] if c["section"] == "users"] == ["dispatcher"]
    assert call(api, "/api/cad/settings/import", {"action": "apply", "settings": exp}, CASEY)[0] == 200
    roles = {o["name"]: o["role"] for o in api.cad.settings.operators()}
    assert roles["Casey"] == "platform_admin" and roles["Amy"] == "dispatcher"
    bad = json.loads(json.dumps(exp))
    bad["operators"][0]["role"] = "owner"
    assert call(api, "/api/cad/settings/import", {"action": "dry_run", "settings": bad}, CASEY)[0] == 400


# -- (g) the platform reads ---------------------------------------------------------------------------------------

def test_the_reads_above_read_by_tier(api):
    for path, tier in rbac.READ_TIER.items():
        for email in (CASEY, AMY, JORDAN, VAL, DEE):
            out = api.read_refused(path, Identity(email=email))
            assert (out is None) == rbac.reaches(ROLE_OF[email], tier), (path, email)
            if out is not None:
                assert out[0] == 403 and tier in ("app", "platform") and rbac.TITLE[tier] in json.loads(out[1])["error"]
        assert api.read_refused(path, None) is None                                  # nobody verified: nothing is checked


def test_the_secret_gets_are_403_for_an_app_admin(api):
    c = api.cad
    c.stations = c.stt_workers = SimpleNamespace(panel=lambda *a: {"stations": []})
    c.station_logs = SimpleNamespace(status=lambda: {"configured": False})
    for path in ("/api/cad/stations", "/api/cad/stt-workers", "/api/cad/tapout", "/api/cad/notify", "/api/cad/health", "/api/cad/perf",
                 "/api/cad/metrics", "/api/cad/logs", "/api/cad/logs/status", "/api/cad/adapter-password", "/api/reception",
                 "/api/cad/export/activity.csv", "/api/cad/intel"):
        for email in (AMY, JORDAN, VAL):
            assert api.get(path, "", Identity(email=email))[0] == 403, (path, email)
    assert api.get("/api/cad/logs/status", "", Identity(email=CASEY))[0] == 200
    # the activity: everyone's is a platform admin's; one's own is anyone's
    assert api.get("/api/cad/activity", "email=" + CASEY, Identity(email=AMY))[0] == 403
    assert api.get("/api/cad/activity", "", Identity(email=AMY))[0] == 200
    assert json.loads(api.get("/api/cad/activity", "", Identity(email=AMY))[1])["all"] is False
    assert json.loads(api.get("/api/cad/activity", "", Identity(email=CASEY))[1])["all"] is True
    # the app tier's: an app admin reads, a dispatcher doesn't; the data sources: app admins and dispatchers, not a viewer
    for path in ("/api/cad/search.csv", "/api/cad/hydrants", "/api/cad/stt/corrections", "/api/cad/intel/export.csv"):
        assert api.read_refused(path, Identity(email=AMY)) is None, path
        assert api.read_refused(path, Identity(email=JORDAN))[0] == 403, path
    assert [api.get("/api/cad/datasources", "", Identity(email=e))[0] for e in (CASEY, AMY, JORDAN, VAL)] == [200, 200, 200, 403]


def test_the_content_readers_see_an_app_admin_as_an_admin(api):
    assert api._may(Identity(email=AMY)) == api._may(Identity(email=CASEY)) == "admin"
    assert api._may(Identity(email=JORDAN)) == "dispatcher" and api._may(Identity(email=VAL)) == "viewer"
    assert rbac.content_may("app_admin") == rbac.content_may("platform_admin") == "admin"


# -- (h) /api/v1 ------------------------------------------------------------------------------------------------

def test_the_v1_routes_name_a_tier_and_the_reads_give_both_admins_the_admin_content(api):
    assert ROLES == {"read", "dispatch", "app", "platform"}
    assert all(r.role in ROLES for r in ROUTES if r.need != "public")
    # every v1 route is a read's floor, one's own phone and choices included; the test alert is an app admin's
    assert {(r.method, r.path, r.role) for r in ROUTES if r.need != "public" and r.role != "read"} == {
        ("PUT", "/api/v1/me/push-tests/{key}", "app")}
    reads = Reads(api.cad)
    got = {e: reads.may(Principal("dev", e)) for e in (CASEY, AMY, JORDAN, VAL, DEE, "nobody@example.org")}
    assert got == {CASEY: "admin", AMY: "admin", JORDAN: "dispatcher", VAL: "viewer", DEE: "viewer", "nobody@example.org": "viewer"}
    st = api.cad.settings.standing_readonly(AMY)
    assert (st["may"], st["role"]) == ("app_admin", "app_admin")
    n = len(api.cad.settings.operators())
    api.cad.settings.standing_readonly("nobody@example.org")
    assert len(api.cad.settings.operators()) == n                                    # a GET never adds anyone


def test_the_settings_page_carries_the_tiers_for_the_ui(api):
    t = api.cad.settings_get()["tiers"]
    assert t["sections"] == rbac.SECTION_TIER and t["default"] == "platform" and t["levels"] == list(LEVELS)
    assert t["reads"] == rbac.READ_TIER and {r["need"] for r in t["routes"]} <= {*LEVELS, "section", "body"}
    assert api.cad.settings_get()["operator_roles"] == list(OPERATOR_ROLES)


# -- review fixes ------------------------------------------------------------------------------------------------

INTEL_WRITES = ([("intel", {"action": x, "key": k}) for x in ("set", "reset") for k in ("push", "per_hour", "infer", "infer_model")]
                + [("intel", {"action": x}) for x in ("pack", "category", "rule", "local", "reset")]
                + [("atc", {"action": x, "key": k}) for x in ("set", "reset") for k in ("identify", "map", "vocab")])


@pytest.mark.parametrize("email", [AMY, JORDAN, VAL, DEE])
def test_the_intel_and_atc_settings_are_a_platform_admins(api, email):
    """Platform > Alerts: every write of both cards, and the read of the rules page."""
    before = api.cad.settings.overrides()
    for sec, body in INTEL_WRITES:
        assert needs(f"/api/cad/settings/{sec}", body) == "platform", (sec, body)
        code, out = call(api, f"/api/cad/settings/{sec}", {**body, "value": False}, email)
        assert code == 403, (sec, body, out)
        if email != DEE:
            assert out["error"].startswith("Platform admins only"), (sec, body, out)
    assert api.cad.settings.overrides() == before
    code, raw, _ = api.get("/api/cad/intel", "", Identity(email=email))
    assert code == 403 and "Platform > Alerts > Intel" in json.loads(raw)["error"]


def test_a_platform_admin_writes_the_intel_and_atc_settings(api):
    for sec, body in (("intel", {"action": "set", "key": "per_hour", "value": 7}),
                      ("atc", {"action": "set", "key": "map", "value": False})):
        code, out = call(api, f"/api/cad/settings/{sec}", body, CASEY)
        assert code == 200, (sec, out)
    assert api.read_refused("/api/cad/intel", Identity(email=CASEY)) is None


def test_a_body_of_the_wrong_shape_is_the_higher_tier_not_a_500(api):
    for body in ({"action": ["set"]}, {"action": {"a": 1}}, {"action": "set", "key": ["infer_model"]}, {"action": 5}):
        for sec in ("intel", "stt", "dispatch", "users"):
            assert needs(f"/api/cad/settings/{sec}", body) == "platform", (sec, body)
        code, out = call(api, "/api/cad/settings/intel", body, AMY)
        assert code == 403, body
        assert call(api, "/api/cad/settings/intel", body, CASEY)[0] == 400                   # the op says what it wants
    assert needs("/api/cad/settings/dispatch", {"action": ["preview"]}) == "platform"
    assert needs("/api/cad/something", {"action": ["x"]}) == "platform"
    for role in (["platform_admin"], {"r": 1}, 5):
        code, out = users(api, AMY, action="edit", id=api.ids["Val"], role=role)
        assert code == 403, role
        code, out = users(api, CASEY, action="edit", id=api.ids["Val"], role=role)
        assert code == 400, role
    assert rbac.role_of(["x"]) == ["x"]


def test_an_email_cant_be_another_rows_name(api):
    s = api.cad.settings
    post_id = s._users_op("add", {"name": "hand@example.org", "role": "platform_admin"}, "Casey", False, "platform_admin")["id"]
    for who in (AMY, CASEY):
        code, out = users(api, who, action="edit", id=api.ids["Val"], email="hand@example.org")
        assert code == 400 and "another operator's name" in out["error"], who
        code, out = users(api, who, action="add", name="Pat", email="HAND@example.org")
        assert code == 400 and "another operator's name" in out["error"], who
    assert s._operator(post_id)["email"] == "" and s._operator(api.ids["Val"])["email"] == VAL
    assert users(api, AMY, action="edit", id=api.ids["Val"], email="val2@example.org")[0] == 200       # an ordinary change
