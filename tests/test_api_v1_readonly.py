"""The owner's rule (docs/mobile-api.md "Scope"): the mobile app is a situational-awareness tool and `/api/v1` must not
modify the hub's or the CAD's data. This is the permanent guard: (a) no route but a GET unless it is named below with a
reason, (b) a read of every kind, as every kind of person, leaves every table of cad.sqlite and the CAD's change counter
exactly as it was. The first run of (b) found `Reads.may()` adding an unknown email to the CAD's `operators` table (a
dispatcher!), a settings-audit row and a store.rev bump through Settings.person(). Everything here is invented."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from sizeup import docfiles, docstore
from sizeup.api.v1 import documents
from sizeup.api.v1.basemap import MapFiles
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.responding import ResponderService
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.routes import ROUTES
from sizeup.api.v1.switches import Switches
from sizeup.cad.airport_alerts import AirportAlert
from sizeup.incoming import IncomingPages
from sizeup.prealert import PreAlerts
from sizeup.cloud.hubstore import MonitorDb
from sizeup.responders import CadCalls, CadPeople, Responders
from tests.test_responders import Blob
from tests.test_api_v1_reads import link_radio, seed
from tests.test_preplan_docs import png
from tests.test_settings import post

# The ONLY non-GET routes /api/v1 may have, by (method, path): the app's own device bookkeeping (sign-in sessions and
# push registration, in hub.sqlite; never the CAD). Empty on purpose: the pull requests that build them add their routes
# here, each with the reason, and the owner decides the boundary. A route that changes a unit, an acknowledgement, a
# note, a dispatch or an incident is never allowed here (docs/mobile-api.md "Scope").
DEVICE_BOOKKEEPING: dict[tuple[str, str], str] = {
    ("PUT", "/api/v1/me/push"): "a phone registers its own push address: its own row in push_phones, hub.sqlite (#563)",
    ("DELETE", "/api/v1/me/push"): "a phone removes its own push address: its own rows in hub.sqlite (#563)",
    ("PUT", "/api/v1/me/push-choices"): "a person's own alert choices: their row in push_choices, hub.sqlite (#563)",
    ("PUT", "/api/v1/me/card"): "the update token of the caller's own lock screen card: push_cards, hub.sqlite",
    ("DELETE", "/api/v1/me/card"): "the caller's own lock screen card's token is removed: push_cards, hub.sqlite",
    ("PUT", "/api/v1/me/card-start"): "the caller's own phone's push-to-start token: push_cards, hub.sqlite",
    ("DELETE", "/api/v1/me/card-start"): "the caller's own phone's push-to-start token is removed: push_cards, hub.sqlite",
    ("PUT", "/api/v1/me/alert-times"):
        "how long alerts took to reach the caller's own phone, times only, in hub.sqlite (#1431)",
    ("PUT", "/api/v1/me/incidents/{id}/acknowledgement"): "a person has seen a notice: their row in hub.sqlite (#1349)",
    ("PUT", "/api/v1/me/push-tests/{key}"): "one test alert to the caller's own phone: a push_outbox row (#563)",
    # (decided 2026-12-24, docs/mobile-api.md "Scope"): these write the pre-alert's own tables, never a call or a unit
    ("PUT", "/api/v1/me/incoming-pages/{key}"): "raising an incoming page, by a person an admin allowed to (#1229)",
    ("PUT", "/api/v1/me/incoming-pages/{key}/details"): "what the person says of their own incoming page (#1229)",
    ("PUT", "/api/v1/me/incoming-pages/{key}/cancellation"): "cancelling the person's own incoming page (#1229)",
    ("PUT", "/api/v1/me/incidents/{id}/response"):
        "the person's own answer for a call, kept in hub.sqlite (#567): no incident, unit or chronology changes",
    ("PUT", "/api/v1/me/duty"):
        "the person's own duty, kept in hub.sqlite (#567): nothing of the CAD changes",
    ("PUT", "/api/v1/me/area/sharing"):
        "the person's own yes to in-the-area (#1223), in hub.sqlite and the area object: nothing of the CAD changes",
    ("PUT", "/api/v1/me/area"):
        "whether the person's own phone is in the area, and at which firehouse (#1275): nothing of the CAD changes",
    ("PUT", "/api/v1/me/area/checks"):
        "what the person's own phone's automatic duty checks found, no position, its own table in hub.sqlite (#1680)",
    ("PUT", "/api/v1/me/profile"):
        "the person's own company, one column of their own row on the user list, audited (#1273): no call, unit or role",
    ("PUT", "/api/v1/me/rig/position"):
        "where the person's own rig is, held in memory (#1285): no call, unit status or chronology changes",
    ("PUT", "/api/v1/me/rig/sharing"):
        "the person's yes or no to sharing their location while responding (#1380): their own row in hub.sqlite",
    ("DELETE", "/api/v1/me/rig/phone"):
        "no phone of the person's stands in for their rig any more (#1392): nothing of a call or unit",
    ("PUT", "/api/v1/me/rig/phone"):
        "which of the person's phones stands in for their rig, or none of it (#1285): nothing of a call or unit",
    # (decided 2026-12-25): the app's one write to cad.sqlite: a building's pre-plan points, address notes and site
    # documents, by a person given "Add site information" (#1327); never a call, a unit or a call's note
    ("PUT", "/api/v1/me/site-points/{key}"): "adding a pre-plan point, by a person who may (#1327)",
    ("PUT", "/api/v1/me/site/points/{id}"): "changing a pre-plan point, by a person who may (#1327)",
    ("DELETE", "/api/v1/me/site/points/{id}"): "removing a pre-plan point, by a person who may (#1327)",
    ("PUT", "/api/v1/me/site-notes/{key}"): "adding an address note, by a person who may (#1327)",
    ("PUT", "/api/v1/me/site/notes/{id}"): "changing an address note, by a person who may (#1327)",
    ("DELETE", "/api/v1/me/site/notes/{id}"): "expiring an address note, by a person who may (#1327)",
    ("PUT", "/api/v1/me/site-documents/{key}"): "adding a site document, by a person who may (#1327)",
    ("PUT", "/api/v1/me/site/documents/{id}"): "changing a site document, by a person who may (#1327)",
    ("DELETE", "/api/v1/me/site/documents/{id}"): "removing a site document, by a person who may (#1327)",
}

PEOPLE = {"Bearer t-viewer": "val@example.org", "Bearer t-dispatcher": "jordan@example.org",
          "Bearer t-admin": "casey@example.org", "Bearer t-unknown": "newcomer@example.org",
          "Bearer t-inactive": "dee@example.org"}


def resolver(headers):
    email = PEOPLE.get(headers.get("Authorization") or "")
    return Principal("dev-" + email.split("@")[0], email) if email else None


def make_v1(cad):
    cad.responders = ResponderService(Responders(MonitorDb(":memory:"), CadPeople(cad.store), CadCalls(cad.store),
                                                 blob=Blob()), cad, lambda: True)
    # (stream on too: the change log's routes then reach their own fail-closed 503, not a flag-off 404)
    flags = {"reads": True, "auth": True, "incoming_page": True, "responders": True, "stream": True, "media": True, "rigs": True, "map_objects": True,
             "around": True, "documents": True, "listen": True, "lookup": True,
             "site_info": True, "profiles": True, "area": True, "map_outlines": True, "map_base": True}
    cad.profiles = True
    v1 = V1(switches=Switches(lambda: True, lambda: flags), resolver=resolver, cad=cad,
            limits=Limits(clock=_ticks()))
    v1.map_files = MapFiles(SimpleNamespace(info=lambda: {        # a base map there is, described only
        "version": "0" * 16, "date": "", "bytes": 1, "sha256": "0" * 64, "min_zoom": 0, "max_zoom": 14}))
    return v1


def _ticks():
    n = [0.0]

    def clock():
        n[0] += 1.0                                    # a second a request: a test is never rate limited
        return n[0]
    return clock


def fingerprint(cad) -> dict:
    """Every table of cad.sqlite (found here, so a table added later is covered), each as a hash of all its rows, plus
    the CAD's change counter."""
    out = {"store.rev": cad.store.rev}
    names = [r[0] for r in cad.store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    for name in names:
        if name.startswith("sqlite_"):
            continue
        try:
            rows = cad.store.db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
        except Exception:  # noqa: BLE001 - a table with no rowid (WITHOUT ROWID): its natural order
            rows = cad.store.db.execute(f'SELECT * FROM "{name}"').fetchall()
        out[name] = hashlib.sha256(json.dumps([list(map(repr, r)) for r in rows]).encode()).hexdigest()
    return out


def test_every_route_is_a_get_unless_it_is_named_device_bookkeeping_with_a_reason():
    for r in ROUTES:
        if r.method != "GET":
            assert (r.method, r.path) in DEVICE_BOOKKEEPING, f"{r.method} {r.path}: a write, not allowed (see Scope)"
    for key, why in DEVICE_BOOKKEEPING.items():
        assert key in {(r.method, r.path) for r in ROUTES} and len(why) > 20, key        # no stale name, a real reason
        assert key[1].startswith(("/api/v1/devices", "/api/v1/me")), f"{key}: only the app's own bookkeeping"


def test_the_writes_flag_does_not_exist():
    from sizeup.api.v1.switches import FEATURES
    assert "writes" not in FEATURES
    on = Switches(lambda: True, lambda: {"reads": True, "writes": True})
    assert "writes" not in on.features() and on.allows("writes") is False        # an unknown flag is off


@pytest.fixture
def cad(tmp_path):
    c, ids = seed(tmp_path, calls=4)
    c.ids = ids
    from tests.test_api_v1_places import with_places
    with_places(c, tmp_path / "gaz.sqlite")
    link_radio(c, ids[0], "FG1-ours", "", "Engine 60 on scene")
    c.premise.create({"incident_id": ids[0], "text": "Knox box at the side door", "category": "access",
                      "operator": "Casey"})
    post(c, "premise_visibility", action="set", key="medical", value="admin")
    c.prealert = PreAlerts(c, log=lambda m: None)            # the incoming-page button on, with one ring to read
    c.prealert.page = IncomingPages(c.prealert)
    c.prealert.ring({"id": "m1", "topic": "example", "time": c.clock(), "title": "STATION PHONE RINGING", "message": ""})
    return c


# The change log's routes (#561) answer 503 here, as in production: they fail closed until sign-in supplies the feed's
# visibility and device checks (#652). This guard calls them to prove the unwired answer writes nothing; the log's own
# read-only proof, with a live feed and recorder, is tests/test_api_v1_changes.py::
# test_the_log_only_reads_cad_sqlite_nothing_is_ever_written_to_it (it fingerprints every table of cad.sqlite).
FAIL_CLOSED = {"/api/v1/changes", "/api/v1/stream"}


def all_gets(cad, tmp_path, monkeypatch):
    """Every GET route of the table, as a (path, query) to call."""
    paths = {"/api/v1/snapshot": "", "/api/v1/incidents": "limit=2", "/api/v1/units": "limit=5", "/api/v1/alarms": "",
             "/api/v1/incoming-page": "",
             "/api/v1/listen": "channel=fm:FG1",
             "/api/v1/me": "", "/api/v1/me/profile": "", "/api/v1/duty": "", "/api/v1/area": "", "/api/v1/channels": "",
             "/api/v1/places": "q=example+school",
             "/api/v1/changes": "", "/api/v1/stream": "", "/api/v1/rigs": "",
             "/api/v1/site": "lat=41.0&lon=-73.66",
             "/api/v1/layers": "",
             "/api/v1/map/roads": "", "/api/v1/map/hydrants": "", "/api/v1/map/firehouses": "",
             "/api/v1/map/sites": "", "/api/v1/map/outlines": "", "/api/v1/map/outlines/all": "",
             "/api/v1/map/base": ""}
    with cad.store.tx() as db:                    # one hydrant of the hub's own, for the map's read (#1709)
        db.execute("INSERT INTO hydrants (key, lat, lon, created_at, updated_at) VALUES ('h1', 41.0, -73.66, 0, 0)")
    # a recording to read (#564): a row on a channel with Record on, and its audio
    link_radio(cad, cad.ids[0], "FG1-clip", "", "On scene")
    cad.channel_record, cad.has_clip = lambda label: True, lambda cid: cid == "FG1-clip"
    cad.clip_audio = lambda cid: b"RIFF" + bytes(64)
    # and a site document (#1256): its file and a page (no drawing here: the page is made up)
    cad.preplan_docs.store = docstore.FsDocStore(tmp_path / "docs")
    did = cad.preplan_docs.upload({"kind": "photo", "title": "Example photo", "incident_id": cad.ids[0]},
                                  png())["doc"]["id"]
    monkeypatch.setattr(docfiles, "page_image", lambda *a: b"\xff\xd8\xff" + bytes(16))
    monkeypatch.setattr(docfiles, "can_plan_images", lambda: True)
    # and a pre-alert (#1461), one for everyone who may read
    alert, _ = cad.airport_alerts.raise_alert(AirportAlert("atc", "emergency", "x", "HPN ATC: emergency", push=False))
    out = []
    for r in ROUTES:
        # (/me/push reads hub.sqlite, never the CAD's tables: tests/test_push.py shows a read creates nothing there)
        # a place's size-up writes its line in the person's activity, the one read that may (tests/test_api_v1_places.py
        # holds it to that table)
        if r.method != "GET" or r.path in ("/api/v1/meta", "/api/v1/me/push", "/api/v1/places/size-up"):
            continue
        if r.path == "/api/v1/clips/{id}/audio":
            out += [(r.path.replace("{id}", i), "") for i in ("FG1-clip", "999999")]
        elif r.path == "/api/v1/channels/{key}/recordings":
            out += [(r.path.replace("{key}", k), "") for k in ("fm:FG1", "999999")]
        elif r.path.startswith("/api/v1/documents/"):
            out += [(r.path.replace("{id}", str(i)).replace("{page}", "1"), "") for i in (did, 999999)]
        elif r.path == "/api/v1/map/base/{version}":   # (no file here)
            out += [(r.path.replace("{version}", "999999"), "")]
        elif r.path == "/api/v1/layers/{key}":            # (no data here: the read of one that is not there)
            out += [(r.path.replace("{key}", "999999"), "")]
        elif r.path == "/api/v1/map/outlines/{z}/{x}/{y}":
            out.append((r.path.replace("{z}", "15").replace("{x}", "999999").replace("{y}", "1"), ""))
        elif "{listen_id}" in r.path:
            out.append((r.path.replace("{listen_id}", "999999"), ""))
        elif r.path == "/api/v1/prealerts/{id}":
            out += [(r.path.replace("{id}", i), "") for i in (f"aircraft:{alert['id']}", "radio:999999")]
        elif "{id}" in r.path:
            out += [(r.path.replace("{id}", str(i)), "") for i in cad.ids + [999999]]       # and one that is not there
        else:
            assert r.path in paths, f"{r.path}: a new read route: add it to this guard"
            out.append((r.path, paths[r.path]))
    return out


@pytest.mark.parametrize("token", sorted(PEOPLE))
def test_no_read_changes_a_byte_of_the_cad_for_any_kind_of_person(cad, token, tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "LOG_OPENS", False)     # (the one write a read may make: test_api_v1_documents.py)
    people_before = cad.store.one("SELECT COUNT(*) AS n FROM operators")["n"]
    gets = all_gets(cad, tmp_path, monkeypatch)    # (it seeds the recording and the document: before the fingerprint)
    before = fingerprint(cad)
    v1 = make_v1(cad)
    for path, query in gets:
        status = v1.respond("GET", path, query, {"Authorization": token})[0]
        if path == "/api/v1/map/sites" and status == 503:     # the first ask only starts working the outlines out
            cad.mapobjects.wait()                             # (inside the guard: that work writes nothing either)
            status = v1.respond("GET", path, query, {"Authorization": token})[0]
        if token != "Bearer t-inactive" and path in FAIL_CLOSED:
            assert status == 503, (path, status)
            continue
        # (responder status is for the people on the list; an unknown email can't sign in, and is refused here too)
        refused = token == "Bearer t-inactive" or (token == "Bearer t-unknown" and path.endswith(("/responders", "/duty", "/area", "/profile")))
        assert status in ((403,) if refused else (200, 404)), (path, status)
        if "999999" not in path:
            assert status == (403 if refused else 200), path
    assert fingerprint(cad) == before
    assert cad.store.one("SELECT COUNT(*) AS n FROM operators")["n"] == people_before     # nobody was added by a read


def test_a_persons_own_answer_and_duty_change_nothing_in_the_cad(cad):
    v1 = make_v1(cad)
    before = fingerprint(cad)
    for path, body in ((f"/api/v1/me/incidents/{cad.ids[0]}/response", {"status": "responding", "to": "scene"}),
                       ("/api/v1/me/duty", {"on": True})):
        raw = json.dumps({**body, "seq": 1, "age_s": 0}).encode()
        status, out, _, _ = v1.respond("PUT", path, "", {"Authorization": "Bearer t-viewer"}, read=lambda n: raw)
        assert status == 200 and json.loads(out)["result"] == "applied", (path, out)
    assert fingerprint(cad) == before


def test_an_unknown_email_is_a_viewer_and_is_never_added(cad):
    before = fingerprint(cad)
    st = cad.settings.standing_readonly("Newcomer@Example.org")
    assert (st["role"], st["may"], st["active"], st["email"]) == ("viewer", "viewer", True, "newcomer@example.org")
    assert fingerprint(cad) == before
    assert cad.store.one("SELECT COUNT(*) AS n FROM operators WHERE email = 'newcomer@example.org'")["n"] == 0
    assert cad.store.one("SELECT COUNT(*) AS n FROM settings_audit WHERE key = 'newcomer@example.org'")["n"] == 0


def test_standing_readonly_is_standing_for_everyone_who_is_on_the_list(cad):
    for email in ("val@example.org", "jordan@example.org", "casey@example.org", "dee@example.org"):
        a, b = cad.settings.standing_readonly(email), cad.settings.standing(email)
        assert {k: a[k] for k in ("email", "role", "active", "may", "bootstrap")} == \
            {k: b[k] for k in ("email", "role", "active", "may", "bootstrap")}, email
    assert cad.settings.standing_readonly("dee@example.org")["may"] == "viewer"          # inactive: a viewer
    with pytest.raises(Exception, match="not an email"):
        cad.settings.standing_readonly("not an email")


def test_a_bad_cursor_a_missing_cursor_and_a_304_write_nothing_either(cad):
    v1 = make_v1(cad)
    h = {"Authorization": "Bearer t-unknown"}
    before = fingerprint(cad)
    assert v1.respond("GET", "/api/v1/incidents", "after=garbage", h)[0] == 400
    assert v1.respond("GET", "/api/v1/incidents", "after=", h)[0] == 200
    assert v1.respond("GET", "/api/v1/units", "after=" + "x" * 300, h)[0] == 400
    for path in ("/api/v1/snapshot", "/api/v1/incidents", "/api/v1/units", "/api/v1/alarms",
                 f"/api/v1/incidents/{cad.ids[0]}"):
        etag = v1.respond("GET", path, "", h)[3]["ETag"]
        assert v1.respond("GET", path, "", {**h, "If-None-Match": etag})[0] == 304
    assert fingerprint(cad) == before


def test_with_no_admin_yet_a_read_still_writes_nothing(tmp_path):
    """Before there is an admin everyone signed in may do what an admin does (the console's bootstrap); a read of an
    unknown email still adds no row."""
    from tests.test_cad import make_cad
    c = make_cad(tmp_path)
    c.log = lambda m: None
    before = fingerprint(c)
    st = c.settings.standing_readonly("first@example.org")
    assert st["bootstrap"] is True and st["may"] == "platform_admin"
    assert fingerprint(c) == before
