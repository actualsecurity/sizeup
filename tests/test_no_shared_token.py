"""The shared station token is gone (#1567): a hub.sqlite as the hub before left it is taken on as it is, the old token
is any wrong token, and a hub with no station starts and says so. docs/cloud.md "How station authentication works".

Every id, name and token here is made up."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from sizeup.cloud import stations as st_mod
from sizeup.cloud.health import status_token
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.stations import StationRegistry
from tests.test_cloud import HubRun, _traffic_event, call, hub_cfg, token_for

OLD_SHARED = "shared-station-token-0123456789"
SLOT = token_for("st-new")


def left_by_the_old_hub(state: Path) -> None:
    """The stations' part of hub.sqlite after: the shared token learned "st-old", an admin renamed it (Set id), the
    station got its own token, the shared one was retired; another station was added and revoked."""
    state.mkdir(parents=True)
    mdb = MonitorDb(state / "hub.sqlite")
    reg = StationRegistry(mdb, log=lambda m: None)
    mdb.db.execute(st_mod.SCHEMA)
    for tok in (SLOT, token_for("st-gone")):
        sid = tok.split(".")[1]
        mdb.db.execute("INSERT INTO stations (id, name, hash, status_hash, created) VALUES (?, ?, ?, ?, ?)",
                       (sid, sid, st_mod.digest(tok), st_mod.digest(status_token(tok)), time.time()))
    reg.revoke("st-gone")
    for key, value in (("station_legacy_id", "st-new"), ("station_legacy_aliases", "st-old"),
                       ("station_renames", json.dumps([{"from": "st-old", "to": "st-new", "at": time.time()}])),
                       ("station_shared_retired", "1800000000"), ("station_shared_used", "1800000000")):
        mdb.put(key, value)


def the_station_is_taken(url: str, n: int) -> None:
    """Its state (still naming its config's former id), events, logs, jobs, metrics and the status read."""
    code, out = call(url + "/api/station/state", "POST", {"at": time.time(), "status": {"id": "st-old"}}, token=SLOT)
    assert code == 200 and out["station"] == "st-new", out
    code, out = call(url + "/api/station/events", "POST",
                     {"epoch": "e1", "station": "st-old", "events": [_traffic_event(n, f"FG1-{n}", time.time())]},
                     token=SLOT)
    assert code == 200 and out["applied"] == 1, out
    for method, path, body in (("GET", "/api/station/jobs?wait=0", None), ("GET", "/api/station/hello", None),
                               ("POST", "/api/station/metrics", {"v": 1, "station": "st-new", "records": []}),
                               ("GET", "/api/station/status", None)):
        code, out = call(url + path, method, body, token=SLOT)
        assert code == 200, (path, code, out)
    assert call(url + "/api/station/status", token=status_token(SLOT))[0] == 200
    code, out = call(url + "/api/station/logs", "POST", {"station": "st-new", "batch": "b", "lines": []}, token=SLOT)
    assert code not in (401, 409), out


def test_a_hub_takes_on_the_old_hubs_stations_across_a_restart_and_a_takeover(tmp_path):
    state = tmp_path / "hub"
    left_by_the_old_hub(state)
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    try:
        reg = hub.app.hub.stations
        assert reg.primary_id() == "st-new" and reg.aliases() == ["st-old"] and set(reg.moves()) == {"st-old"}
        the_station_is_taken(hub.url, 1)
        assert hub.app.hub.status["id"] == "st-new" and hub.app.hub.health()["state"] != "down"
        assert hub.app.apply_station_renames() == 0                  # (no rows here: nothing to move, no error)
    finally:
        hub.close()
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))                  # a restart
    try:
        the_station_is_taken(hub.url, 2)
    finally:
        hub.close()
    shutil.copytree(state, tmp_path / "next" / "hub")                # the next leader, on its copy
    hub = HubRun(hub_cfg(tmp_path / "next", cloud_token=""))
    try:
        the_station_is_taken(hub.url, 3)
        # the record an older build reads after a rollback, and its own flags, as they were
        assert hub.app.mdb.get("station_legacy_id", "") == "st-new"
        assert hub.app.mdb.get("station_shared_retired", "") == "1800000000"
    finally:
        hub.close()


def test_the_old_shared_token_is_any_wrong_token_and_nothing_says_otherwise(tmp_path):
    left_by_the_old_hub(tmp_path / "hub")
    logs: list[str] = []
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    hub.app.hub.log = logs.append
    try:
        the_station_is_taken(hub.url, 1)
        for tok in (OLD_SHARED, status_token(OLD_SHARED)):
            for path in ("/api/station/jobs?wait=0", "/api/station/status"):
                code, out = call(hub.url + path, token=tok)
                assert code == 401 and out == {"error": "unknown station token", "reason": "token_unknown"}
        assert [m for m in logs if "refused" in m] == ["hub: station request refused: token_unknown"]
        hub.app.health.tick()
        said = json.dumps([hub.app.health.alerts(), hub.app.hub.health(), hub.app.health.model()["hints"]])
        assert "shared token" not in said and "SIZEUP_STATION_TOKEN" not in said
    finally:
        hub.close()


def test_a_hub_with_no_station_starts_and_says_so(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    try:
        assert call(hub.url + "/healthz", token=None)[0] == 200
        assert hub.app.hub.health() == {"state": "down", "word": "no station",
                                        "detail": "no station has been added (Settings > Platform > Stations): "
                                                  "nothing can connect"}
        for tok, reason in ((None, "no_token"), (OLD_SHARED, "token_unknown")):
            code, out = call(hub.url + "/api/station/events", "POST", {}, token=tok)
            assert code == 401 and out["reason"] == reason
        reg = hub.app.hub.stations
        reg.add("st-a")
        reg.revoke("st-a")
        assert hub.app.hub.health()["detail"].startswith("every station token is revoked")
    finally:
        hub.close()


FIRST, SECOND = token_for("st-first"), token_for("st-second")


def two_stations_and_no_record(state: Path) -> None:
    """As the hub before left it when the shared token was retired with the hub's station never recorded: it was [cloud]
    legacy_station_id that said which of the two added stations the hub took."""
    state.mkdir(parents=True)
    mdb = MonitorDb(state / "hub.sqlite")
    mdb.db.execute(st_mod.SCHEMA)
    for tok, created in ((FIRST, 1_700_000_000.0), (SECOND, 1_700_000_600.0)):
        sid = tok.split(".")[1]
        mdb.db.execute("INSERT INTO stations (id, name, hash, status_hash, created, last_used) VALUES (?, ?, ?, ?, ?, ?)",
                       (sid, sid, st_mod.digest(tok), st_mod.digest(status_token(tok)), created, created + 900))
    mdb.put("station_shared_retired", "1800000000")


def post_state(url: str, token: str) -> int:
    return call(url + "/api/station/state", "POST", {"at": time.time(), "status": {}}, token=token)[0]


def test_with_two_stations_and_no_record_the_first_added_stays_the_hubs(tmp_path):
    two_stations_and_no_record(tmp_path / "hub")
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    try:
        assert hub.app.mdb.get("station_legacy_id", "") == "st-first"      # written at the start, before any post
        assert post_state(hub.url, SECOND) == 409 and post_state(hub.url, FIRST) == 200
        assert post_state(hub.url, SECOND) == 409
        hints = [h["text"] for h in hub.app.health.model()["hints"] if h["channel"] == "Stations"]
        assert "the hub takes st-first only: multi-station isn't on yet" in hints
    finally:
        hub.close()
    # a rollback reads that record (before [cloud] legacy_station_id), and this build again after it
    assert MonitorDb(tmp_path / "hub" / "hub.sqlite").get("station_legacy_id", "") == "st-first"
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    try:
        assert post_state(hub.url, SECOND) == 409 and post_state(hub.url, FIRST) == 200
        hub.app.hub.stations.revoke("st-first")                          # recorded: today's rules
        assert post_state(hub.url, FIRST) == 401 and post_state(hub.url, SECOND) == 409
    finally:
        hub.close()


def test_with_the_first_one_revoked_before_any_record_the_second_is_the_hubs(tmp_path):
    two_stations_and_no_record(tmp_path / "hub")
    StationRegistry(MonitorDb(tmp_path / "hub" / "hub.sqlite"), log=lambda m: None).revoke("st-first")
    hub = HubRun(hub_cfg(tmp_path, cloud_token=""))
    try:
        assert hub.app.mdb.get("station_legacy_id", "") == "st-second"
        assert post_state(hub.url, SECOND) == 200 and post_state(hub.url, FIRST) == 401
    finally:
        hub.close()
