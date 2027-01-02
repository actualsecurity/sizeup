"""Station identity on the hub (multi-station design A1, sizeup/cloud/stations.py): each station's own token, which one
the hub takes, the principal every /api/station/ route resolves, the payload's id checked against it, admin
management (Settings > Platform > Stations and the CLI) and the station's side of a refusal.

Every id, name and token here is made up."""

from __future__ import annotations

import gzip
import hmac
import json
import re
import sqlite3
import threading
import urllib.request
from pathlib import Path

import pytest

from sizeup.cad.api import ADMIN_READS, CadApi, needs
from sizeup.cloud import hub as hub_mod
from sizeup.cloud import stations as st_mod
from sizeup.cloud.access import Identity
from sizeup.cloud.client import HubClient, HubError
from sizeup.cloud.health import status_token
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.stations import Principal, Refused, StationError, StationRegistry
from sizeup.web.server import WebServer
from tests.test_cad import make_cad
from tests.test_cloud import TOKEN, HubRun, call, hub_cfg, token_for
from tests.test_roles import CASEY, JORDAN, people
from tests.test_station_logs import GZ, T0, FakeLogs, sink

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def registry(tmp_path, **kw):
    clock = Clock()
    logs: list[str] = []
    reg = StationRegistry(MonitorDb(tmp_path / "hub.sqlite"), clock=clock, log=logs.append, **kw)
    return reg, clock, logs


def refused(fn, *a) -> str:
    with pytest.raises(Refused) as e:
        fn(*a)
    return e.value.reason


# -- tokens ----------------------------------------------------------------------------------------------------------

def test_a_token_is_issued_once_and_only_its_hash_is_kept(tmp_path):
    reg, _, _ = registry(tmp_path)
    tok = reg.add("st-north", "North", by="casey")
    assert re.fullmatch(r"sz1\.st-north\.[A-Za-z0-9_-]{43}", tok)
    assert reg.resolve(tok) == Principal("st-north", "own")
    raw = (tmp_path / "hub.sqlite").read_bytes() + (Path(f"{tmp_path / 'hub.sqlite'}-wal").read_bytes()
                                                    if Path(f"{tmp_path / 'hub.sqlite'}-wal").exists() else b"")
    secret = tok.split(".")[2]
    assert secret.encode() not in raw and tok.encode() not in raw
    assert status_token(tok).encode() not in raw
    row = reg.row("st-north")
    assert row["hash"] == st_mod.digest(tok) and row["status_hash"] == st_mod.digest(status_token(tok))
    with pytest.raises(StationError):
        reg.add("st-north")                          # exists: Rotate
    with pytest.raises(StationError):
        reg.add("North Station")                     # not an id
    assert reg.add("st-south") != reg.add("st-east")


def test_unknown_wrong_secret_and_malformed_tokens_are_refused_alike(tmp_path):
    reg, _, _ = registry(tmp_path)
    tok = reg.add("st-north")
    assert refused(reg.resolve, "") == "no_token"
    bad = tok[:-1] + ("A" if tok[-1] != "A" else "B")
    for t in (bad, "sz1.st-nobody." + "A" * 43, "sz1.st-north.short", "sz1..x", "nonsense-nonsense"):
        assert refused(reg.resolve, t) == "token_unknown", t
    reg.revoke("st-north")
    assert refused(reg.resolve, tok) == "token_revoked"
    assert refused(reg.resolve, bad) == "token_unknown"        # a guess never learns that st-north is revoked


def test_the_check_is_constant_time_for_known_and_unknown_ids(tmp_path, monkeypatch):
    """Every own-token check makes the same compare_digest calls (an unknown id against a dummy hash), so the time taken
    says neither whether the id exists nor how much of the secret matched."""
    reg, _, _ = registry(tmp_path)
    tok = reg.add("st-north")
    seen: list[tuple[int, int]] = []
    real = hmac.compare_digest
    monkeypatch.setattr(st_mod.hmac, "compare_digest", lambda a, b: seen.append((len(a), len(b))) or real(a, b))
    counts = []
    for t in (tok, tok[:-1] + "x", "sz1.st-nobody." + "A" * 43):
        seen.clear()
        try:
            reg.resolve(t)
        except Refused:
            pass
        counts.append(list(seen))
    assert counts[0] == counts[1] == counts[2] == [(64, 64), (64, 64)]


def test_rotate_keeps_the_old_token_for_the_grace_then_refuses_it(tmp_path):
    reg, clock, _ = registry(tmp_path)
    old = reg.add("st-north")
    new = reg.rotate("st-north", by="casey")
    assert new != old and reg.resolve(old).id == "st-north"
    assert reg.resolve(status_token(old), read_only=True).id == "st-north"
    clock.t += st_mod.ROTATE_GRACE_S + 1
    assert refused(reg.resolve, old) == "token_unknown"
    assert refused(reg.resolve, status_token(old), True) == "token_unknown"
    assert reg.resolve(new).id == "st-north"


def test_rotate_never_locks_the_station_out_the_old_token_ends_at_the_new_ones_first_use(tmp_path):
    """#1069: the old token isn't cut off after a few minutes while someone is still on the way to the station's PC: it
    works until the station first comes on the new one (a day at most). Its status token keeps the whole grace (the
    deploy check's secret is changed separately)."""
    reg, clock, logs = registry(tmp_path)
    old = reg.add("st-north")
    new = reg.rotate("st-north", by="casey")
    assert st_mod.ROTATE_GRACE_S >= 12 * 3600
    clock.t += 6 * 3600                                # hours later, still on the old one: taken
    for _ in range(3):
        assert reg.resolve(old) == Principal("st-north", "own")
    assert reg.panel()["stations"][0]["old_token_live"] is True
    assert reg.resolve(new) == Principal("st-north", "own")     # a hello on the new one (an admin's test): nothing ends
    assert reg.resolve(old).id == "st-north"
    reg.settle(reg.resolve(new))                                 # the station itself posts on the new one: the old ends
    assert refused(reg.resolve, old) == "token_unknown"
    assert reg.resolve(status_token(old), read_only=True).id == "st-north"      # (until its grace ends)
    assert reg.panel()["stations"][0]["old_token_live"] is False
    assert any("on its new token" in m for m in logs) and all(new.split(".")[2] not in m for m in logs)
    # rotated twice before the station switches (the first new token lost): the station's own token still opens
    third = reg.rotate("st-north")
    fourth = reg.rotate("st-north")
    assert reg.resolve(new).id == "st-north" and refused(reg.resolve, third) == "token_unknown"
    assert reg.resolve(fourth).id == "st-north"
    reg.settle(reg.resolve(fourth))
    assert refused(reg.resolve, new) == "token_unknown"
    # a revoke in between: neither works, the grace notwithstanding
    newer = reg.rotate("st-north")
    reg.revoke("st-north")
    assert refused(reg.resolve, newer) == "token_revoked" and refused(reg.resolve, new) == "token_unknown"


def test_revoke_is_immediate_for_the_token_its_previous_one_and_its_status_token(tmp_path):
    reg, _, _ = registry(tmp_path)
    old = reg.add("st-north")
    new = reg.rotate("st-north")
    reg.revoke("st-north", by="casey")
    for t in (new, old):
        assert refused(reg.resolve, t) in ("token_revoked", "token_unknown")
    assert refused(reg.resolve, new) == "token_revoked"
    assert refused(reg.resolve, status_token(new), True) == "token_revoked"
    with pytest.raises(StationError):
        reg.revoke("st-north")
    again = reg.rotate("st-north")                    # a new token: active again, the revoked ones never
    assert reg.resolve(again).id == "st-north"
    assert refused(reg.resolve, new) == "token_unknown" and refused(reg.resolve, old) == "token_unknown"


# -- the hub's station: the one it takes until multi-station -----------------------------------------------------------

def test_the_only_station_is_the_hubs_and_the_leader_records_it(tmp_path):
    reg, _, logs = registry(tmp_path)
    assert reg.primary_id() == "" == reg.record_primary()
    reg.add("st-hq")
    assert reg.primary_id() == "st-hq" and reg.mdb.get(st_mod.META_LEGACY, "") == ""    # asking writes nothing
    reg.mdb.may_write = lambda: False                                 # a standby, or a fenced task: the same answer ...
    assert reg.record_primary() == "st-hq" and reg.mdb.get(st_mod.META_LEGACY, "") == ""     # ... never written
    reg.mdb.may_write = lambda: True
    assert reg.record_primary() == "st-hq" == reg.mdb.get(st_mod.META_LEGACY, "")
    assert reg.record_primary() == "st-hq"
    assert [m for m in logs if "is the hub's station" in m] == ["stations: st-hq is the hub's station"]     # once
    reg.add("st-b")
    assert reg.record_primary() == "st-hq" == reg.primary_id()        # a second one changes nothing
    assert StationRegistry(reg.mdb).primary_id() == "st-hq"           # a restart


def test_with_several_stations_and_no_record_the_one_added_first_is_the_hubs(tmp_path):
    reg, clock, _ = registry(tmp_path)
    reg.add("st-z")                                                   # added first, whatever its id sorts as
    clock.t += 60
    reg.add("st-a")
    assert reg.primary_id() == "st-z" == reg.record_primary()
    reg.revoke("st-z")
    assert reg.record_primary() == "st-z"                             # recorded: it stays


def test_with_no_record_and_the_first_one_revoked_the_next_added_is_the_hubs(tmp_path):
    reg, clock, _ = registry(tmp_path)
    reg.add("st-z")
    clock.t += 60
    reg.add("st-a")
    reg.revoke("st-z")
    assert reg.primary_id() == "st-a" == reg.record_primary() == reg.mdb.get(st_mod.META_LEGACY, "")


def test_the_record_stands_while_its_station_exists_and_goes_when_that_is_deleted(tmp_path):
    reg, clock, _ = registry(tmp_path)
    reg.add("st-old")
    assert reg.record_primary() == "st-old"
    clock.t += 60
    reg.add("st-new")
    reg.revoke("st-old")
    assert reg.record_primary() == "st-old"                           # revoked is not gone: a New token brings it back
    reg.delete("st-old")
    assert reg.mdb.get(st_mod.META_LEGACY, "") == "" and reg.primary_id() == "st-new"
    assert reg.record_primary() == "st-new" == reg.mdb.get(st_mod.META_LEGACY, "")


def test_a_record_stands_even_before_its_station_has_a_token(tmp_path):
    reg, _, _ = registry(tmp_path)
    reg.mdb.put(st_mod.META_LEGACY, "st-hq")                          # e.g. the station of the old shared token
    reg.add("st-b")
    assert reg.record_primary() == "st-hq" == reg.primary_id()
    reg.add("st-hq")
    assert reg.record_primary() == "st-hq"


def test_a_token_never_claims_another_id(tmp_path):
    reg, _, _ = registry(tmp_path)
    own = reg.resolve(reg.add("st-b"))
    assert reg.claim(own, "st-b") == "st-b" and reg.claim(own, None) == "st-b"
    assert refused(reg.claim, own, "st-hq") == "id_mismatch"


def test_a_configured_status_token_is_a_secret_of_its_own(tmp_path):
    reg, _, _ = registry(tmp_path, configured_status="configured-status-0123456789")
    reg.add("st-hq")
    assert reg.resolve("configured-status-0123456789", read_only=True) == Principal("st-hq", "status", True)
    assert refused(reg.resolve, "configured-status-0123456789") == "read_only"


def test_a_status_token_reads_status_only(tmp_path):
    reg, _, _ = registry(tmp_path)
    tok = reg.add("st-north")
    assert reg.resolve(status_token(tok), read_only=True) == Principal("st-north", "status", True)
    assert refused(reg.resolve, status_token(tok)) == "read_only"
    assert reg.resolve(tok, read_only=True).id == "st-north"        # the station's own token reads it too


# -- every route, over HTTP --------------------------------------------------------------------------------------------

def test_every_station_route_is_listed_and_resolves_the_principal():
    """STATION_ROUTES is every path Hub.handle serves: a new route has to be listed, and the test below then checks it
    refuses what it should."""
    src = Path(hub_mod.__file__).read_text()
    served = set(re.findall(r'path == "(/api/station/[a-z/]+)"', src))
    listed = {p for _, p in hub_mod.STATION_ROUTES}
    assert served | {"/api/station/jobs/0123456789abcdef"} == listed
    assert "JOB_PATH.fullmatch(path)" in src
    handle = src.split("    def handle(")[1].split("    def _jobs(")[0]
    first_route = min(handle.index(f'"{p}"') for p in served if p != "/api/station/status")
    assert handle.index("self._principal(headers)") < first_route


def test_every_route_refuses_no_unknown_and_revoked_tokens_and_takes_a_stations_own(tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    try:
        reg = hub.app.hub.stations
        gone = reg.add("st-gone")
        reg.revoke("st-gone")
        old = "shared-station-token-0123456789"           # the token every station once shared: any wrong token now
        for method, path in hub_mod.STATION_ROUTES:
            hub.app.hub.fails = st_mod.FailLimit()       # (this test's many refusals: below the per-client limit)
            body = {} if method == "POST" else None
            url = hub.url + path + ("?wait=0" if path.endswith("/jobs") else "")
            for tok, reason in ((None, "no_token"), ("sz1.t." + "A" * 43, "token_unknown"), (gone, "token_revoked"),
                                (old, "token_unknown"), (status_token(old), "token_unknown")):
                code, out = call(url, method, body, token=tok)
                assert code == 401 and out["reason"] == reason, (path, tok, code, out)
                assert (tok or "@@") not in json.dumps(out)
            if path != "/api/station/status":
                code, out = call(url, method, body, token=status_token(TOKEN))
                assert code == 401 and out["reason"] == "read_only", path
            code, out = call(url, method, body, token=TOKEN)
            assert code != 401, (path, code, out)
        assert call(hub.url + "/api/station/status", token=status_token(TOKEN))[0] == 200
        assert call(hub.url + "/api/station/hello")[1] == {"ok": True, "station": "t", "token": "own"}
    finally:
        hub.close()


def test_a_payload_naming_another_station_is_refused_and_logged_once_without_the_token(tmp_path):
    logs: list[str] = []
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    hub.app.hub.log = logs.append
    try:
        tok = hub.app.hub.stations.add("st-b")
        hub.app.hub.stations.log = logs.append
        for path, body in (("/api/station/events", {"epoch": "e1", "station": "t", "events": []}),
                           ("/api/station/state", {"at": 1.0, "status": {"id": "t", "name": "Test"}})):
            for _ in range(3):
                code, out = call(hub.url + path, "POST", body, token=tok)
                assert code == 401 and out["reason"] == "id_mismatch", out
                assert "st-b" in out["error"] and tok.split(".")[2] not in out["error"]
        said = [m for m in logs if "refused" in m]
        # once a minute at most, with both ids
        assert said == ["hub: station request refused: id_mismatch (station st-b): the station says t, the token is st-b"]
        assert all(tok.split(".")[2] not in m for m in logs)
        # its own id, or none (an older station): taken, and Health sees the authenticated id
        assert call(hub.url + "/api/station/state", "POST", {"at": 1.0, "status": {"id": "st-b"}}, token=tok)[0] == 200
        assert call(hub.url + "/api/station/state", "POST", {"at": 1.0, "status": {"name": "x"}}, token=tok)[0] == 200
        assert hub.app.hub.status["id"] == "st-b"
        assert call(hub.url + "/api/station/events", "POST", {"epoch": "e1", "events": []}, token=tok)[0] == 200
    finally:
        hub.close()


def test_a_second_station_is_refused_until_multi_station_and_said_on_health(tmp_path):
    """One outbox cursor, one status, one job queue until design A2-A4: a second station's posts would corrupt them, so
    they are refused (409 multi_station_off); its hello, status and logs (its own stream) still go through."""
    logs: list[str] = []
    hub = HubRun(hub_cfg(tmp_path))
    hub.app.hub.log = logs.append
    try:
        assert call(hub.url + "/api/station/state", "POST", {"at": 1.0, "status": {"id": "t", "name": "Test"}})[0] == 200
        seen = hub.app.hub.last_seen
        other = hub.app.hub.stations.add("st-b")
        for method, path, body in (("POST", "/api/station/events", {"epoch": "b", "station": "st-b", "events": []}),
                                   ("POST", "/api/station/state", {"at": 1.0, "status": {"id": "st-b"}}),
                                   ("GET", "/api/station/jobs?wait=0", None),
                                   ("POST", "/api/station/jobs/0123456789abcdef", {}),
                                   ("POST", "/api/station/aircraft", {}), ("POST", "/api/station/vessels", {})):
            code, out = call(hub.url + path, method, body, token=other)
            assert code == 409 and out["reason"] == "multi_station_off", (path, code, out)
        assert hub.app.hub.status["id"] == "t" and hub.app.hub.last_seen >= seen
        for method, path in (("GET", "/api/station/hello"), ("GET", "/api/station/status")):
            assert call(hub.url + path, method, token=other)[0] == 200
        assert [m for m in logs if "multi_station_off" in m] == ["hub: station request refused: multi_station_off (station st-b)"]
        hints = hub.app.health.model()["hints"]
        assert any(h["channel"] == "Stations" and "st-b" in h["text"] for h in hints)
        assert "st-b" in hub.app.hub.health()["detail"]
        assert "st-b" in hub.app.hub.stations.panel()["others"]
        c = HubClient(hub.url, other)
        with pytest.raises(HubError) as e:
            c.request("GET", "/api/station/jobs?wait=0")
        assert e.value.status == 409 and "multi_station_off" in str(e.value) and other.split(".")[2] not in str(e.value)
    finally:
        hub.close()


def test_the_station_log_stream_is_named_after_the_authenticated_id():
    fake = FakeLogs()
    sl = sink(fake)
    lines = [[int(T0 * 1000), "sizeup-station", "info", "hello"]]
    body = gzip.compress(json.dumps({"v": 1, "station": "st-b", "batch": "b", "lines": lines}).encode())
    code, out = sl.ingest(body, GZ, station=lambda claimed: "st-b" if claimed in ("st-b", None) else (_ for _ in ()).throw(
        Refused("id_mismatch")))
    assert code == 200 and out["accepted"] and list(fake.streams)[0].startswith("st-b-")
    body = gzip.compress(json.dumps({"v": 1, "batch": "b", "lines": lines}).encode())     # no id: the token's
    sl.ingest(body, GZ, station=lambda claimed: "st-b")
    assert all(s.startswith("st-b-") for s in fake.streams)
    with pytest.raises(Refused):
        sl.ingest(gzip.compress(json.dumps({"v": 1, "station": "st-a", "batch": "b", "lines": lines}).encode()), GZ,
                  station=lambda claimed: (_ for _ in ()).throw(Refused("id_mismatch")))


# -- no startup writes ---------------------------------------------------------------------------------------------------

def test_the_table_is_made_on_first_use_never_at_the_start(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    try:
        db = sqlite3.connect(Path(hub.app.cfg.cad_db).parent / "hub.sqlite")
        assert "stations" not in {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        assert call(hub.url + "/api/station/jobs?wait=0")[0] == 401          # no station added: refused, no table
        assert "stations" not in {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        assert hub.app.hub.stations.panel()["stations"] == []
        hub.app.hub.stations.add("st-b")
        assert "stations" in {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    finally:
        hub.close()


# -- admins: Settings > Platform > Stations ----------------------------------------------------------------------------

@pytest.fixture
def admin(tmp_path):
    cad = make_cad(tmp_path)
    people(cad)
    reg, clock, logs = registry(tmp_path)
    cad.stations = reg
    return CadApi(cad), cad, reg


def j(res):
    return res[0], json.loads(res[1])


def test_only_a_signed_in_admin_reads_or_manages_stations(admin):
    api, cad, reg = admin
    assert "/api/cad/stations" in ADMIN_READS and needs("/api/cad/stations") == "platform"
    for who in (None, Identity(email=JORDAN)):
        assert api.get("/api/cad/stations", "", who)[0] == 403
        assert api.post("/api/cad/stations", json.dumps({"action": "add", "id": "st-x"}).encode(), who)[0] == 403
    assert reg.rows() == []
    code, out = j(api.get("/api/cad/stations", "", Identity(email=CASEY)))
    assert code == 200 and out["primary"] == "" and out["stations"] == [] and "shared" not in out


def test_add_rotate_revoke_rename_are_audited_without_a_token(admin):
    api, cad, reg = admin
    me = Identity(email=CASEY)
    code, out = j(api.post("/api/cad/stations", json.dumps({"action": "add", "id": "st-north", "name": "North"}).encode(), me))
    assert code == 200 and out["token"].startswith("sz1.st-north.") and out["status_token"] == status_token(out["token"])
    tokens = [out["token"], out["status_token"]]
    code, out = j(api.post("/api/cad/stations", json.dumps({"action": "rotate", "id": "st-north"}).encode(), me))
    assert code == 200 and out["token"] not in tokens
    tokens += [out["token"], out["status_token"]]
    for body in ({"action": "rename", "id": "st-north", "name": "North house"}, {"action": "revoke", "id": "st-north"}):
        assert api.post("/api/cad/stations", json.dumps(body).encode(), me)[0] == 200
    code, out = j(api.post("/api/cad/stations", json.dumps({"action": "add", "id": "Bad Id"}).encode(), me))
    assert code == 400 and "id:" in out["error"]
    code, panel = j(api.get("/api/cad/stations", "", me))
    (row,) = panel["stations"]
    assert row["id"] == "st-north" and row["name"] == "North house" and row["revoked"]
    assert "hash" not in json.dumps(panel) and not any(t in json.dumps(panel) for t in tokens)
    audit = cad.settings.audit_log("system")
    keys = [r["key"] for r in audit]
    assert {"stations/st-north", "stations/st-north/name"} <= set(keys)
    acts = cad.activity.rows(CASEY, "", None, 50)
    blob = json.dumps(audit) + json.dumps(acts)
    assert not any(t in blob for t in tokens) and "sz1." not in blob
    assert any(a["summary"] == "Stations: add st-north" for a in acts)


def test_the_shared_tokens_actions_are_gone(admin):
    api, _, reg = admin
    for action in ("shared_id", "retire_shared", "restore_shared"):
        code, out = j(api.post("/api/cad/stations", json.dumps({"action": action, "id": "st-x"}).encode(),
                               Identity(email=CASEY)))
        assert code == 400 and out["error"] == "action: add, rename, rotate, revoke, delete, listen or stop"
    assert reg.rows() == []


def test_the_new_token_answer_is_not_cached(tmp_path):
    cad = make_cad(tmp_path)
    people(cad)
    reg, _, _ = registry(tmp_path)
    cad.stations = reg

    class Access:
        def identify(self, headers):
            e = headers.get("X-Test-User")
            return Identity(email=e) if e else None
    srv = WebServer("127.0.0.1", 0, {}, lambda: {}, lambda c: None, cad=CadApi(cad), access=Access(),
                    role="hub")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.httpd.server_address[1]}/api/cad/stations"
        req = urllib.request.Request(url, method="POST", data=json.dumps({"action": "add", "id": "st-x"}).encode(),
                                     headers={"Content-Type": "application/json", "X-Test-User": CASEY})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.headers.get("Cache-Control") == "no-store"
            assert json.loads(r.read())["token"].startswith("sz1.st-x.")
    finally:
        srv.shutdown()


# -- the CLI (inside the hub task, in an emergency) ------------------------------------------------------------------

def cli_env(monkeypatch, tmp_path) -> Path:
    """The hub task's environment as `aws ecs execute-command` gives it: no SIZEUP_LEASE_FILE (only the supervisor's
    app child has it), the supervisor's run dir. Returns that run dir (made)."""
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    monkeypatch.delenv("SIZEUP_LEASE_FILE", raising=False)
    monkeypatch.delenv("LITESTREAM_BUCKET", raising=False)
    monkeypatch.setenv("SIZEUP_RUN_DIR", str(run))
    monkeypatch.setenv("SIZEUP_CONFIG", str(tmp_path / "no-config.toml"))
    return run


def lease(run: Path, ours: bool = True) -> None:
    """The supervisor's lease file (sizeup/handoff.py): ours = valid now (the container's monotonic clock)."""
    import time as _t
    (run / "lease.json").write_text(json.dumps({"generation": 7, "holder": "task-a",
                                                "valid_until": _t.monotonic() + (30 if ours else -1)}))


def test_the_cli_writes_only_on_the_task_holding_the_lease(tmp_path, capsys, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    MonitorDb(state / "hub.sqlite")
    run = cli_env(monkeypatch, tmp_path)
    add = ["--state", str(state), "add", "st-x"]
    assert st_mod.main(add) == 3                                  # the supervisor's run dir, no lease: a standby
    assert "can't show it is the leader" in capsys.readouterr().err
    lease(run, ours=False)
    assert st_mod.main(add) == 3                                  # a lease that isn't current: refused
    assert "isn't the leader" in capsys.readouterr().err
    assert st_mod.main(["--state", str(state), "--no-lease", *add[2:]]) == 3   # --no-lease never beats a lease file
    lease(run)
    assert st_mod.main(add) == 0                                  # the leader
    # through SIZEUP_LEASE_FILE too, as the app child has it
    monkeypatch.setenv("SIZEUP_LEASE_FILE", str(run / "lease.json"))
    assert st_mod.leader_problem() is None
    # a hub without the supervisor (one process): only with --no-lease, and never where a supervisor runs
    monkeypatch.delenv("SIZEUP_LEASE_FILE")
    monkeypatch.setenv("SIZEUP_RUN_DIR", str(tmp_path / "nothing-here"))
    assert st_mod.leader_problem() is not None and st_mod.leader_problem(no_lease=True) is None
    monkeypatch.setenv("LITESTREAM_BUCKET", "made-up-bucket")
    assert st_mod.leader_problem(no_lease=True) is not None
    assert st_mod.main(["--state", str(state), "list"]) == 0      # reading needs no lease
    assert StationRegistry(MonitorDb(state / "hub.sqlite")).row("st-x") is not None


def test_the_cli_adds_lists_and_revokes(tmp_path, capsys, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    MonitorDb(state / "hub.sqlite")
    cad = make_cad(state)                              # its cad.sqlite: the CLI writes the Settings audit there
    run = cli_env(monkeypatch, tmp_path)
    lease(run)                                         # this is the leader task (the supervisor's lease file)
    assert st_mod.main(["--state", str(state), "--by", "ops", "add", "st-cli", "--name", "CLI"]) == 0
    out = capsys.readouterr().out
    tok = re.search(r"SIZEUP_STATION_TOKEN=(sz1\.st-cli\.\S+)", out).group(1)
    assert status_token(tok) in out
    reg = StationRegistry(MonitorDb(state / "hub.sqlite"))
    assert reg.resolve(tok).id == "st-cli"
    assert st_mod.main(["--state", str(state), "list"]) == 0
    listed = capsys.readouterr().out
    assert "st-cli" in listed and "CLI" in listed and tok not in listed and "the hub's station: st-cli" in listed
    ops = ["--state", str(state), "--by", "ops"]
    assert st_mod.main([*ops, "revoke", "st-cli"]) == 0
    assert refused(reg.resolve, tok) == "token_revoked"           # the running hub's next request: refused
    assert st_mod.main([*ops, "revoke", "st-cli"]) == 1
    audit = cad.settings.audit_log("system")
    assert {(r["operator"], r["key"], r["new"]) for r in audit} >= {
        ("ops (CLI)", "stations/st-cli", "added (CLI)"), ("ops (CLI)", "stations/st-cli", "revoked")}
    assert tok not in json.dumps(audit)
    assert st_mod.main(["--state", str(tmp_path / "nowhere"), "list"]) == 2


def test_an_old_files_legacy_station_id_is_ignored_and_a_hub_reads_no_station_token(tmp_path, monkeypatch):
    from sizeup.config import load
    monkeypatch.setenv("SIZEUP_STATE_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SIZEUP_STATION_TOKEN", "short")          # a task definition from before: not read, not checked
    p = tmp_path / "c.toml"
    p.write_text('[cloud]\nrole = "hub"\nlegacy_station_id = "' + "x" * 65 + '"\n')
    cfg = load(p)
    assert cfg.cloud_token == "" and not hasattr(cfg, "cloud_legacy_station_id")
    assert load(ROOT / "deploy/hub/config.hub.toml").cloud_token == ""


# -- the station's side --------------------------------------------------------------------------------------------

def test_the_station_says_why_the_hub_refused_it_without_the_token(tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    try:
        tok = hub.app.hub.stations.add("st-b")
        hub.app.hub.stations.revoke("st-b")
        c = HubClient(hub.url, tok)
        with pytest.raises(HubError) as e:
            c.request("GET", "/api/station/hello")
        msg = str(e.value)
        assert e.value.status == 401 and "token_revoked" in msg and "Rotate" in msg and tok.split(".")[2] not in msg
    finally:
        hub.close()


def test_a_refusal_is_logged_even_in_the_middle_of_an_outage():
    from sizeup.cloud.station import StationLink
    said: list[str] = []
    link = StationLink.__new__(StationLink)
    link._lock, link.log, link.error_since, link.last_error = threading.Lock(), said.append, None, ""
    link._fail(HubError("can't reach the hub: timeout"))
    link._fail(HubError("can't reach the hub: timeout"))
    refusal = HubError("hub refused this station (token_revoked): revoked", 401, reason="token_revoked")
    link._fail(refusal)
    link._fail(refusal)
    from sizeup.cloud.client import REFUSED_HINT          # (#930) the type and the hub's reason, never the hub's text
    assert said == ["hub link: Error: HubError",
                    f"hub link: Error: HubError 401: hub refused this station (token_revoked) · {REFUSED_HINT['token_revoked']}"]


@pytest.fixture
def cloudflare():
    """A stand-in for what is in front of the hub: `answer` = (status, headers, body) for every request."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Front(BaseHTTPRequestHandler):
        by_path: dict = {}                  # another answer for one path
        answer: tuple = (403, {"cf-mitigated": "challenge", "Content-Type": "text/html"}, b"<html>Just a moment...</html>")

        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, headers, body = type(self).by_path.get(self.path, type(self).answer)
            self.send_response(status)
            for k, v in {**headers, "Content-Length": str(len(body))}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Front)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    Front.url = f"http://127.0.0.1:{srv.server_port}"
    try:
        yield Front
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)


def test_a_bot_challenge_is_said_as_cloudflares_not_as_a_wrong_token(cloudflare):
    from sizeup.cloud.client import BLOCKED, BLOCKED_SAID, REJECTED
    c = HubClient(cloudflare.url, "invented")
    for status in (403, 429, 503):
        cloudflare.answer = (status, *cloudflare.answer[1:])
        for ask in (lambda: c.request("POST", "/api/station/events", {"events": []}), lambda: c.get_bytes("/x")):
            with pytest.raises(HubError) as e:
                ask()
            assert (e.value.status, e.value.reason, str(e.value)) == (status, BLOCKED, BLOCKED_SAID)
            assert e.value.status not in REJECTED                 # kept in the outbox, sent again as it is
    # a 403 without the header, or with another word in it, is not this
    for headers in ({}, {"cf-mitigated": "other"}):
        cloudflare.answer = (403, headers, b"no")
        with pytest.raises(HubError) as e:
            c.request("GET", "/api/station/hello")
        assert e.value.reason == "" and "hub said 403" in str(e.value)
    # the wait it asks for is taken, as for any other answer
    cloudflare.answer = (503, {"cf-mitigated": "challenge", "Retry-After": "30"}, b"")
    for ask in (lambda: c.request("GET", "/api/station/hello"), lambda: c.get_bytes("/x")):
        with pytest.raises(HubError) as e:
            ask()
        assert e.value.retry_after == 30 and e.value.reason == BLOCKED
    c.close()


def test_a_bot_challenge_is_logged_when_it_starts_even_in_an_outage_and_once():
    from sizeup.cloud.client import BLOCKED, BLOCKED_SAID
    from sizeup.cloud.station import StationLink
    said: list[str] = []
    link = StationLink.__new__(StationLink)
    link._lock, link.log, link.error_since, link.last_error = threading.Lock(), said.append, None, ""
    link.last_ok, link.cfg = None, type("Cfg", (), {"cloud_hub_url": "https://hub.example"})
    block = HubError(BLOCKED_SAID, 403, reason=BLOCKED)
    refusal = HubError("hub refused this station (token_revoked): revoked", 401, reason="token_revoked")
    for _ in range(2):                                            # the second time after it was connected again
        said.clear()
        link._fail(HubError("can't reach the hub: timeout"))
        link._fail(block)
        link._fail(block)
        assert said == ["hub link: Error: HubError", f"hub link: Error: HubError 403: {BLOCKED_SAID}"]
        assert link.last_error == BLOCKED_SAID                    # whole, in the status row
        for e in (refusal, block, refusal, block):                # in turn: each said once
            link._fail(e)
        assert len(said) == 3 and "token_revoked" in said[2]
        link._ok()


def test_the_hub_check_tells_a_bot_challenge_from_a_wrong_token(cloudflare, tmp_path):
    """What `sizeup-station doctor` prints (POST /api/station-mode/test)."""
    from sizeup.cloud.client import BLOCKED_SAID
    from sizeup.cloud.stationmode import StationMode
    mode = StationMode.__new__(StationMode)
    mode._lock, mode.forward, mode.problem, mode.hub_url = threading.RLock(), False, "", cloudflare.url
    mode._values = {"token": "invented"}
    mode._resolve = lambda: None
    assert mode.test({}) == {"ok": False, "status": 403, "text": BLOCKED_SAID}
    cloudflare.by_path = {"/api/station/hello": (200, {}, b"{}")}      # let through where the station needs it only
    said = mode.test({})
    assert said["ok"] and "doesn't need it" in said["text"] and "blocking" not in said["text"]
    cloudflare.by_path["/healthz"] = (200, {}, b"{}")                # an empty answer: no error to look at
    assert mode.test({})["ok"]
    cloudflare.by_path = {}
    cloudflare.answer = (403, {}, b"no")
    assert "Refused" in mode.test({})["text"]
    cloudflare.answer = (401, {}, b"{}")
    assert "refused the token" in mode.test({})["text"]


def test_a_station_token_in_a_log_line_is_scrubbed_but_its_id_kept():
    from sizeup import logscrub
    tok = st_mod.make_token("st-north")
    out = logscrub.scrub(f"hub link: tried {tok} again") or ""
    assert tok.split(".")[2] not in out and "sz1.st-north." in out


def test_the_station_code_runs_on_the_station_python():
    """client.py and station.py run under the station's Python 3.12 (Ubuntu 24.04): nothing newer in what changed."""
    import ast
    for f in ("sizeup/cloud/client.py", "sizeup/cloud/station.py", "sizeup/cloud/stations.py"):
        ast.parse((ROOT / f).read_text(), feature_version=(3, 12))
