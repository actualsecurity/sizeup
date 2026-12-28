"""Site information from the app (#1327, sizeup/cad/siteinfo.py): /api/v1/site and the writes under /api/v1/me/. Who may
read and write, never twice, never over someone else's change, the upload's checks, and the console's side of it.
Everything is invented."""
from __future__ import annotations

import json
import socket
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import quote

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1.handler import V1
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from sizeup.cad import siteinfo as site
from sizeup.cad import preplan_docs as ppd
from sizeup.cad.api import CadApi
from sizeup.cloud.access import Identity
from sizeup.docstore import FsDocStore
from tests import openapi_spec as oas
from tests.test_api_v1 import serve
from tests.test_api_v1_reads import LAT, LON, TICK, hdr, resolver, seed
from tests.test_api_v1_places import with_places
from tests.test_preplan_docs import jpeg_with_gps, png
from tests.test_roles import CASEY, JORDAN, VAL, call
from tests.test_settings import post

DOC = oas.spec()
AT = {"lat": LAT + 100 * 0.00009, "lon": LON}


@pytest.fixture
def cad(tmp_path):
    c, c_ids = seed(tmp_path, calls=1)
    c.preplan_docs.store = FsDocStore(tmp_path / "docs")
    c.site_info = True
    allow(c, CASEY)                      # the app asks for the box whatever the role; Val's is for a test to give
    allow(c, JORDAN)
    return c


@pytest.fixture
def v1(cad):
    return V1(switches=Switches(lambda: True, lambda: {"reads": True, "site_info": True}), resolver=resolver, cad=cad,
              limits=Limits(clock=lambda: float(next(TICK))))


class Body:
    """What server.py hands v1 to read a body with."""

    def __init__(self, data: bytes):
        self.data, self.reads = data, 0

    def __call__(self, limit):
        return self.data if len(self.data) <= limit else None

    def into(self, f, n, read_s, total_s, pace=0.0, grace_s=0.0):
        self.reads += 1
        f.write(self.data[:n])
        return len(self.data) >= n


def req(v1, method, path, who="val", body=None, query="", template=None, headers=None):
    raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    h = {**hdr(who), **(headers or {})}
    if raw is not None:
        h["Content-Length"] = str(len(raw))
    status, out, ctype, _ = v1.respond(method, path, query, h, read=Body(raw) if raw is not None else None)
    obj = json.loads(out) if out else None
    if template:
        schema = oas.response_schema(DOC, method, template, status)
        errors = [e.message for e in Draft202012Validator(schema).iter_errors(obj)]
        assert not errors, (status, errors)
    return status, obj


def get_site(v1, who="val", at=AT):
    return req(v1, "GET", "/api/v1/site", who, query=f"lat={at['lat']}&lon={at['lon']}", template="/api/v1/site")


def add_point(v1, who="jordan", key=None, **body):
    key = key or str(uuid.uuid4())
    return req(v1, "PUT", f"/api/v1/me/site-points/{key}", who, {"kind": "stairs", **AT, "site": AT, **body},
               template="/api/v1/me/site-points/{key}")


def add_doc(v1, who="jordan", key=None, data=None, **meta):
    key = key or str(uuid.uuid4())
    meta = {"kind": "photo", "title": "Rear door", "site": AT, **meta}
    return req(v1, "PUT", f"/api/v1/me/site-documents/{key}", who, data or png(),
               template="/api/v1/me/site-documents/{key}", headers={"X-Sizeup-Doc": quote(json.dumps(meta))})


def change(v1, what, iid, who="jordan", **body):
    return req(v1, "PUT", f"/api/v1/me/site/{what}/{iid}", who, body, template=f"/api/v1/me/site/{what}/{{id}}")


def remove(v1, what, iid, version, who="jordan"):
    return req(v1, "DELETE", f"/api/v1/me/site/{what}/{iid}", who, query=f"version={version}",
               template=f"/api/v1/me/site/{what}/{{id}}")


def allow(cad, email, on=True):
    oid = cad.store.one("SELECT id FROM operators WHERE email = ?", (email,))["id"]
    post(cad, "users", action="edit", id=oid, can_site=on)


def test_with_the_feature_off_there_is_nothing(cad):
    off = V1(switches=Switches(lambda: True, lambda: {"reads": True}), resolver=resolver, cad=cad)
    for method, path in (("GET", "/api/v1/site"), ("PUT", f"/api/v1/me/site-points/{uuid.uuid4()}"),
                         ("DELETE", "/api/v1/me/site/documents/1")):
        assert off.respond(method, path, "", hdr("casey"))[0] == 404


def test_a_dispatcher_adds_a_point_and_a_photo_and_everyone_reads_them_with_no_call(v1, cad):
    status, out = add_point(v1, label="Rear stairs", level="2")
    assert status == 200 and out["point"]["kind"] == "stairs" and out["point"]["version"] == 1, out
    status, out = add_doc(v1, lat=AT["lat"], lon=AT["lon"], heading=270, note="Far end", floor="1")
    assert status == 200, out
    assert (out["document"]["lat"], out["document"]["heading"], out["document"]["note"]) == (AT["lat"], 270.0, "Far end")
    status, obj = get_site(v1)
    assert status == 200 and [p["label"] for p in obj["points"]] == ["Rear stairs"]
    assert [d["title"] for d in obj["documents"]] == ["Rear door"]
    assert obj["may"] == {"add": False, "change_any": False, "admin_only": False}
    assert not obj["points"][0]["can_change"] and not obj["documents"][0]["can_change"]
    assert "stairs" in [k["kind"] for k in obj["kinds"]["points"]]
    assert [a["summary"] for a in cad.store.q("SELECT summary FROM user_activity ORDER BY id")][-2:] == [
        f"Added pre-plan point 1 in the app", f"Uploaded site doc 1 in the app"]
    assert len(cad.store.q("SELECT 1 FROM settings_audit WHERE section IN ('preplan', 'preplan_docs')")) == 2


def test_the_permission_is_off_until_given_and_covers_only_what_the_person_added(v1, cad):
    assert add_point(v1, "val")[0] == 403 and add_doc(v1, "val")[0] == 403
    theirs = add_point(v1, "jordan")[1]["point"]
    allow(cad, VAL)
    assert get_site(v1)[1]["may"]["add"] is True
    mine = add_point(v1, "val", label="Mine")[1]["point"]
    assert mine["can_change"]
    assert change(v1, "points", theirs["id"], "val", version=1, note="x")[0] == 403
    assert remove(v1, "points", theirs["id"], 1, "val")[0] == 403
    assert change(v1, "points", mine["id"], "val", version=1, note="x")[0] == 200
    assert change(v1, "points", mine["id"], "jordan", version=2, note="y")[0] == 200     # a dispatcher: anyone's
    allow(cad, VAL, False)
    assert change(v1, "points", mine["id"], "val", version=3, note="z")[0] == 403


def test_a_send_repeated_adds_once_and_a_stale_change_changes_nothing(v1, cad):
    key = str(uuid.uuid4())
    a, b = add_point(v1, key=key)[1], add_point(v1, key=key)[1]
    assert a["point"]["id"] == b["point"]["id"] and len(cad.store.q("SELECT 1 FROM preplan_points")) == 1
    key = str(uuid.uuid4())
    a, b = add_doc(v1, key=key)[1], add_doc(v1, key=key)[1]
    assert a["document"]["id"] == b["document"]["id"] and len(cad.store.q("SELECT 1 FROM preplan_docs")) == 1
    pid = "1"
    assert change(v1, "points", pid, version=1, note="first")[1]["point"]["version"] == 2
    assert change(v1, "points", pid, version=1, note="first")[0] == 200                  # repeated: already so
    status, out = change(v1, "points", pid, "casey", version=1, note="other")
    assert status == 409 and out["error"]["code"] == "version_conflict" and out["error"]["version"] == 2
    assert remove(v1, "points", pid, 1)[0] == 409
    assert remove(v1, "points", pid, 2)[1]["result"] == "removed"
    assert remove(v1, "points", pid, 2)[1]["result"] == "removed"
    assert remove(v1, "points", pid, 2, "casey")[0] == 404
    assert add_doc(v1, "jordan")[1]["result"] == "saved"
    assert change(v1, "documents", "1", version=1, lat=AT["lat"], lon=AT["lon"], heading=90)[1]["document"]["version"] == 2
    assert change(v1, "documents", "1", version=1, heading=180)[0] == 409
    off = change(v1, "documents", "1", version=2, lat=None, lon=None)[1]["document"]
    assert (off["lat"], off["heading"]) == (None, None)
    assert remove(v1, "documents", "1", 3)[1]["result"] == "removed"
    assert not list((cad.preplan_docs.store.root).rglob("original.*")) or len(cad.store.q("SELECT 1 FROM preplan_docs")) > 1


def test_the_console_edit_raises_the_version_and_cannot_be_overwritten_from_a_stale_one(v1, cad):
    add_point(v1)
    api = CadApi(cad)
    status, out = call(api, "/api/cad/preplan/1", {"note": "from the website"}, CASEY)
    assert status == 200, out
    assert change(v1, "points", "1", version=1, note="from a phone")[0] == 409
    assert cad.store.one("SELECT note FROM preplan_points")["note"] == "from the website"


def test_admin_only_and_restricted_items_do_not_exist_for_others(v1, cad):
    doc = add_doc(v1, "casey", admin_only=True)[1]["document"]
    assert add_doc(v1, "jordan", admin_only=True)[0] == 403
    allow(cad, VAL)
    post(cad, "premise_visibility", action="set", key="knox_box", value="dispatcher")
    knox = add_point(v1, "jordan", kind="knox_box")[1]["point"]
    for who in ("jordan", "val"):
        obj = get_site(v1, who)[1]
        assert obj["documents"] == []
        assert change(v1, "documents", doc["id"], who, version=1, title="x")[0] == 404
    obj = get_site(v1, "val")[1]
    assert obj["points"] == [] and "knox_box" not in [k["kind"] for k in obj["kinds"]["points"]]
    assert add_point(v1, "val", kind="knox_box")[0] == 400
    assert change(v1, "points", knox["id"], "val", version=1, note="x")[0] == 404
    assert [d["id"] for d in get_site(v1, "casey")[1]["documents"]] == [doc["id"]]


def test_the_upload_is_judged_by_content_loses_its_metadata_and_is_limited(v1, cad, monkeypatch):
    status, out = add_doc(v1, data=b"<html>not a picture</html>")
    assert status == 422 and out["error"]["code"] == "bad_file"
    photo = jpeg_with_gps()
    assert b"ExampleCam" in photo
    assert add_doc(v1, data=photo)[0] == 200
    stored = next(cad.preplan_docs.store.root.rglob("original.jpg")).read_bytes()
    assert b"ExampleCam" not in stored and b"<script" not in stored
    monkeypatch.setattr(ppd, "MAX_BYTES", 10)
    assert add_doc(v1)[0] == 413
    monkeypatch.undo()
    monkeypatch.setattr(site, "DOCS_A_BUILDING", 1)
    assert add_doc(v1)[1]["error"]["code"] == "site_full"
    monkeypatch.setattr(site, "UPLOADS_A_DAY", 1)
    status, out = add_doc(v1)
    assert status == 429 and out["error"]["code"] == "daily_limit"
    assert 86000 < out["error"]["retry_after_s"] <= 86400
    monkeypatch.undo()
    with cad.siteinfo.receiving(JORDAN):
        assert add_doc(v1)[0] == 503                                 # one going for this person
        assert add_doc(v1, "casey")[0] == 200                        # someone else's is not held up
    monkeypatch.setattr(site, "RECEIVING", 1)
    with cad.siteinfo.receiving(CASEY):
        assert add_doc(v1)[0] == 503
    monkeypatch.undo()
    monkeypatch.setattr(site, "PROCESS_WAIT_S", 0.01)
    assert site.PROCESSING.acquire(blocking=False)
    try:
        assert add_doc(v1)[0] == 503
    finally:
        site.PROCESSING.release()
    assert ppd.UPLOADS.acquire(blocking=False) and ppd.UPLOADS.acquire(blocking=False)      # the console's: untouched
    ppd.UPLOADS.release(), ppd.UPLOADS.release()


def test_a_refused_uploads_body_is_read_away_never_kept(v1, cad):
    body = Body(png())
    h = {**hdr("val"), "Content-Length": str(len(body.data)), "X-Sizeup-Doc": "{}"}
    assert v1.respond("PUT", f"/api/v1/me/site-documents/{uuid.uuid4()}", "", h, read=body)[0] == 403
    assert body.reads == 1 and not cad.store.q("SELECT 1 FROM preplan_docs")
    h["Content-Length"] = str(10**9)                                        # past what is read away: left unread
    assert v1.respond("PUT", f"/api/v1/me/site-documents/{uuid.uuid4()}", "", h, read=body)[0] == 403
    assert body.reads == 1


def test_bodies_that_are_not_the_schema_are_refused(v1, cad):
    for extra in ({"_author": VAL}, {"_may": "admin"}, {"kind": 3}, {"priority": "1"}):
        assert add_point(v1, **extra)[0] == 400, extra
    assert add_doc(v1, _author=CASEY)[0] == 200                      # "_...": the server's own, dropped
    assert cad.store.one("SELECT author FROM preplan_docs")["author"] == JORDAN
    assert add_doc(v1, nope="x")[0] == 400
    assert add_doc(v1, heading=90)[0] == 400
    assert req(v1, "GET", "/api/v1/site", query="lat=1")[0] == 400
    assert req(v1, "GET", "/api/v1/site", query="place=abc")[0] == 404


def test_the_console_cannot_claim_the_apps_fields(cad):
    api = CadApi(cad)
    status, _ = call(api, "/api/cad/preplan", {"kind": "stairs", **AT, "_author": VAL, "_key": "k"}, JORDAN)
    assert status == 200
    assert cad.store.one("SELECT author, client_key FROM preplan_points") == {"author": None, "client_key": None}


def test_the_permission_is_on_the_persons_page_only_with_the_feature(cad):
    allow(cad, VAL)
    page = cad.settings.page()
    assert page["site_info"] and [o for o in page["operators"] if o["email"] == VAL][0]["can_site"]
    cad.site_info = False
    assert "site_info" not in cad.settings.page()


def test_over_the_real_server_a_file_goes_up_a_stall_frees_the_slot_and_delete_works(cad, monkeypatch):
    on = Switches(lambda: True, lambda: {"reads": True, "site_info": True})
    srv, url = serve(role="hub", cad=CadApi(cad), mobile=on, mobile_resolver=resolver)

    def send(method, path, data=None, headers=None, who="jordan"):
        r = urllib.request.Request(url + path, data=data, method=method, headers={**hdr(who), **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=20) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        meta = {"X-Sizeup-Doc": quote(json.dumps({"kind": "photo", "title": "Side door", "site": AT}))}
        big = png(600, 600)
        status, out = send("PUT", f"/api/v1/me/site-documents/{uuid.uuid4()}", big, meta)
        assert status == 200, out
        status, out = send("DELETE", f"/api/v1/me/site/documents/{out['document']['id']}?version=1")
        assert status == 200 and out["result"] == "removed", out
        # a full title and note in emoji: past 4096 characters encoded, and near the most allowed
        meta = {"kind": "photo", "title": "\U0001F6AA" * ppd.TITLE_MAX, "note": "\U0001F692" * ppd.NOTE_MAX, "site": AT}
        head = quote(json.dumps(meta, ensure_ascii=False))
        assert len(head) > 4096
        head += "%20" * ((site.MAX_HEADER - len(head)) // 3)                    # (JSON ignores trailing spaces)
        status, out = send("PUT", f"/api/v1/me/site-documents/{uuid.uuid4()}", png(), {"X-Sizeup-Doc": head})
        assert status == 200 and out["document"]["note"] == meta["note"] and len(head) > 8100, out
        status, out = send("PUT", f"/api/v1/me/site-documents/{uuid.uuid4()}", png(),
                           {"X-Sizeup-Doc": head + "%20" * 40})
        assert status == 400, out
        monkeypatch.setattr(cad.siteinfo, "upload_read_s", 0.3)
        meta = {"X-Sizeup-Doc": quote(json.dumps({"kind": "photo", "title": "Side door", "site": AT}))}
        with socket.create_connection(("127.0.0.1", srv.httpd.server_address[1]), timeout=10) as s:
            s.sendall((f"PUT /api/v1/me/site-documents/{uuid.uuid4()} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer tok-jordan\r\n"
                       f"X-Sizeup-Doc: {meta['X-Sizeup-Doc']}\r\nContent-Length: 5000\r\n\r\n").encode() + b"\x89PNG")
            assert s.recv(200).split()[1] == b"408"
        assert send("PUT", f"/api/v1/me/site-documents/{uuid.uuid4()}", big, meta)[0] == 200       # the slot is free
    finally:
        srv.shutdown()


def test_a_database_from_before_gets_the_columns(tmp_path):
    from sizeup.cad.preplan import add_columns
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (id INTEGER)")
    for _ in range(2):
        add_columns(db, "t", (("version", "INTEGER NOT NULL DEFAULT 1"), ("client_key", "TEXT")))
    assert [r[1] for r in db.execute("PRAGMA table_info(t)")] == ["id", "version", "client_key"]


def test_me_says_what_may_be_added_and_a_permission_taken_away_is_refused_at_the_write(v1, cad):
    signed = V1(switches=Switches(lambda: True, lambda: {"auth": True, "reads": True, "site_info": True}), resolver=resolver,
                cad=cad, limits=Limits(clock=lambda: float(next(TICK))))

    def me(who, on=signed):
        status, out = req(on, "GET", "/api/v1/me", who, template="/api/v1/me")
        assert status == 200, out
        return out

    assert me("val")["site_info"] == {"add": False, "note_kinds": [], "point_kinds": [], "document_kinds": []}
    post(cad, "premise_visibility", action="set", key="knox_box", value="dispatcher")
    allow(cad, VAL)
    mine = me("val")["site_info"]
    assert mine["add"] and "knox_box" not in [k["kind"] for k in mine["point_kinds"]]
    assert "photo" in [k["kind"] for k in mine["document_kinds"]]
    assert "knox_box" in [k["kind"] for k in me("jordan")["site_info"]["point_kinds"]]
    allow(cad, VAL, False)                                   # the app may still hold what it was told
    assert add_point(v1, "val")[0] == 403 and add_doc(v1, "val")[0] == 403
    assert me("val")["site_info"]["add"] is False
    off = V1(switches=Switches(lambda: True, lambda: {"auth": True, "reads": True}), resolver=resolver, cad=cad,
             limits=Limits(clock=lambda: float(next(TICK))))
    assert "site_info" not in me("val", off)


def test_a_place_of_the_search_is_the_building_its_look_up_reads(cad, tmp_path):
    with_places(cad, tmp_path / "gaz.sqlite")
    cad.addrs.catch_up()
    v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True, "documents": True, "lookup": True, "site_info": True}),
            resolver=resolver, cad=cad, limits=Limits(clock=lambda: float(next(TICK))))
    found = req(v1, "GET", "/api/v1/places", query="q=106+example+ave")[1]["items"][0]
    at = {"place": found["id"]}
    status, out = add_point(v1, lat=found["lat"], lon=found["lon"], site=at)
    assert status == 200, out
    status, out = add_doc(v1, site=at, lat=found["lat"], lon=found["lon"], heading=90, note="Far end")
    assert status == 200, out
    status, got = req(v1, "GET", "/api/v1/site", "val", query=f"place={found['id']}", template="/api/v1/site")
    assert status == 200 and len(got["points"]) == 1 and len(got["documents"]) == 1, got
    looked = req(v1, "GET", "/api/v1/places/size-up", "val", query=f"id={found['id']}")[1]
    assert [d["id"] for d in looked["documents"]] == [got["documents"][0]["id"]]
    assert (looked["documents"][0]["heading"], looked["documents"][0]["note"]) == (90.0, "Far end")
    assert req(v1, "GET", "/api/v1/site", query=f"place={found['id'][:-2]}xx")[0] == 404


def test_places_and_points_are_limited_to_our_area_and_near_the_building(v1, cad):
    for lat, lon in ((89.99999, 0.0), (0.0, 0.0), (51.5, -0.1)):
        assert req(v1, "GET", "/api/v1/site", query=f"lat={lat}&lon={lon}")[0] == 400
        assert add_point(v1, lat=lat, lon=lon, site=AT)[0] == 400
        assert add_point(v1, site={"lat": lat, "lon": lon})[0] == 400
    far = AT["lat"] + 0.02                                                                  # about 2 km
    assert add_point(v1, lat=far, site=AT)[0] == 400
    pid = add_point(v1)[1]["point"]["id"]
    assert change(v1, "points", pid, version=1, lat=89.99999, lon=0.0)[0] == 400
    assert change(v1, "points", pid, version=1, lat=far, lon=AT["lon"])[0] == 400
    status, out = change(v1, "points", pid, version=1, lat=AT["lat"] + 0.006, lon=AT["lon"])      # about 660 m
    assert status == 200, out
    assert change(v1, "points", pid, version=2, lat=AT["lat"] + 0.012, lon=AT["lon"])[0] == 400   # step by step: no further
    api = CadApi(cad)
    assert call(api, f"/api/cad/preplan/{pid}", {"lat": far, "lon": AT["lon"]}, CASEY)[0] == 200    # the website's is free
    assert change(v1, "points", pid, version=3, lat=far + 0.001, lon=AT["lon"])[0] == 200


def test_a_move_counts_towards_the_buildings_points(v1, cad, monkeypatch):
    monkeypatch.setattr(site, "POINTS_A_BUILDING", 1)
    add_point(v1)
    other = {"lat": AT["lat"] + 0.005, "lon": AT["lon"]}
    pid = add_point(v1, **other, site=other)[1]["point"]["id"]
    status, out = change(v1, "points", pid, version=1, lat=AT["lat"], lon=AT["lon"])
    assert status == 409 and out["error"]["code"] == "site_full", out


def test_points_and_refused_files_have_a_day_of_their_own(v1, cad, monkeypatch):
    monkeypatch.setattr(site, "POINTS_A_DAY", 2)
    pid = add_point(v1)[1]["point"]["id"]
    assert remove(v1, "points", pid, 1)[0] == 200 and add_point(v1)[0] == 200                 # a removed one counts
    status, out = add_point(v1)
    assert status == 429 and out["error"]["code"] == "daily_limit"
    monkeypatch.setattr(site, "REFUSED_A_DAY", 2)
    for _ in range(2):
        assert add_doc(v1, data=b"not a picture")[0] == 422
    status, out = add_doc(v1)
    assert status == 429 and out["error"]["code"] == "daily_limit" and out["error"]["retry_after_s"] > 0
    assert add_doc(v1, "casey")[0] == 200


def test_an_upload_a_restart_cut_short_is_stored_on_the_next_send(v1, cad):
    key = str(uuid.uuid4())
    add_doc(v1, key=key)
    cad.store.db.execute("UPDATE preplan_docs SET active = ?", (ppd.PENDING,))                 # as a restart would leave it
    status, out = add_doc(v1, key=key)
    assert status == 200 and out["result"] == "saved", out


def test_an_answer_given_before_the_body_still_arrives(cad, monkeypatch):
    """A resend of a stored file, a person not allowed and a busy hub: each answer is read by a client that sends the
    whole body first."""
    on = Switches(lambda: True, lambda: {"reads": True, "site_info": True})
    srv, url = serve(role="hub", cad=CadApi(cad), mobile=on, mobile_resolver=resolver)
    big = png() + b"\0" * 4_000_000                                                          # past a socket's buffers

    def send(who, key, data=big):
        meta = {"X-Sizeup-Doc": quote(json.dumps({"kind": "photo", "title": "Side door", "site": AT}))}
        r = urllib.request.Request(f"{url}/api/v1/me/site-documents/{key}", data=data, method="PUT",
                                   headers={**hdr(who), **meta})
        try:
            with urllib.request.urlopen(r, timeout=20) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        key = str(uuid.uuid4())
        assert send("jordan", key)[0] == 200
        assert send("jordan", key)[0] == 200                                                  # stored already
        assert send("val", str(uuid.uuid4()))[0] == 403
        with cad.siteinfo.receiving(JORDAN):
            assert send("jordan", str(uuid.uuid4()))[0] == 503
    finally:
        srv.shutdown()


def test_a_body_that_comes_too_slowly_is_given_up(cad, monkeypatch):
    on = Switches(lambda: True, lambda: {"reads": True, "site_info": True})
    srv, url = serve(role="hub", cad=CadApi(cad), mobile=on, mobile_resolver=resolver)
    monkeypatch.setattr(cad.siteinfo, "upload_grace_s", 0.2)
    monkeypatch.setattr(cad.siteinfo, "upload_pace", 10_000.0)
    meta = quote(json.dumps({"kind": "photo", "title": "Side door", "site": AT}))
    try:
        with socket.create_connection(("127.0.0.1", srv.httpd.server_address[1]), timeout=15) as s:
            s.sendall((f"PUT /api/v1/me/site-documents/{uuid.uuid4()} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer "
                       f"tok-jordan\r\nX-Sizeup-Doc: {meta}\r\nContent-Length: 50000\r\n\r\n").encode())
            s.settimeout(0.3)
            began, answer = time.monotonic(), b""
            while not answer and time.monotonic() - began < 10:
                try:
                    s.sendall(b"x" * 100)                                    # a few hundred bytes a second
                    answer = s.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
            assert answer.startswith(b"HTTP/1.1 408"), answer[:100]
    finally:
        srv.shutdown()



def _web_point(cad, who):
    body = {"kind": "stairs", "lat": AT["lat"], "lon": AT["lon"], "label": "From the website"}
    return call(CadApi(cad), "/api/cad/preplan", body, who)


@pytest.mark.parametrize("box", [True, False], ids=["box", "no-box"])
@pytest.mark.parametrize("email,who,editor", [(VAL, "val", False), (JORDAN, "jordan", True), (CASEY, "casey", True)],
                         ids=["viewer", "dispatcher", "admin"])
def test_in_the_app_the_box_alone_decides_whatever_the_role(v1, cad, email, who, editor, box):
    """The box off: nothing is offered and every write gets the one 403, a dispatcher's and an admin's too."""
    other, other_email = ("jordan", JORDAN) if who != "jordan" else ("casey", CASEY)
    theirs = add_point(v1, other)[1]["point"]
    allow(cad, email)
    mine = add_point(v1, who, label="Mine")[1]["point"]
    doc = add_doc(v1, who)[1]["document"]
    allow(cad, email, box)
    offer = cad.siteinfo.offer(Principal("dev-x", email))
    assert offer["add"] is box and bool(offer["point_kinds"]) is box and bool(offer["document_kinds"]) is box
    got = get_site(v1, who)[1]
    assert got["may"]["add"] is box and got["may"]["change_any"] is (box and editor)
    assert {p["id"]: p["can_change"] for p in got["points"]} == {mine["id"]: box, theirs["id"]: box and editor}
    assert [d["can_change"] for d in got["documents"]] == [box]
    refused = {"error": {"code": "forbidden", "message": "you may not add site information"}}
    for status, out in (add_point(v1, who), add_doc(v1, who), change(v1, "points", mine["id"], who, version=1, note="x"),
                        change(v1, "documents", doc["id"], who, version=doc["version"], note="x")):
        assert status == (200 if box else 403), out
        assert box or out == refused
    status, out = change(v1, "points", theirs["id"], who, version=1, note="y")
    assert status == (200 if box and editor else 403), out
    version = cad.store.one("SELECT version FROM preplan_points WHERE id = ?", (int(mine["id"]),))["version"]
    status, out = remove(v1, "points", mine["id"], version, who)
    assert status == (200 if box else 403), out
    assert box or out == refused
    assert _web_point(cad, email)[0] == (200 if editor else 403)           # the website: by role, box or not
