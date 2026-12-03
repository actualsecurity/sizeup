"""Each station's row on Settings > Station > Stations (#1069, sizeup/cloud/stationview.py and Hub.station_live): its
state, build against the hub's ("behind" after the threshold, kept across a restart), health numbers from its own
status, error log lines, the token it came on; a second station refused until multi-station still gets a row and
nothing else; the failed-auth limit never refuses a good token; no token anywhere it shouldn't be.

The status is the recorded station-state vector (contracts/vectors/station-state/valid/with-status.json: the station
code's own shape). Every id, build, address and token here is made up."""

from __future__ import annotations

import copy
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud import stations as st_mod
from sizeup.cloud import stationview as sv
from sizeup.cloud.access import Identity
from sizeup.cloud.hubstore import MonitorDb
from sizeup.cloud.stationview import StationView, brief
from tests.test_cloud import TOKEN, HubRun, call, hub_cfg
from tests.test_roles import CASEY, people

ROOT = Path(__file__).resolve().parent.parent
STATE = json.loads((ROOT / "contracts/vectors/station-state/valid/with-status.json").read_text())
HUB_BUILD = "a" * 40
OLD_BUILD = "b" * 40


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def status(**kw) -> dict:
    st = copy.deepcopy(STATE["status"])
    st.pop("talkgroups", None)
    for k, v in kw.items():
        st[k] = v
    return st


def post(url, body, token, ip=None):
    """(status, JSON) with an optional CF-Connecting-IP (Cloudflare's, in front of the hub)."""
    req = urllib.request.Request(url, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                                          **({"CF-Connecting-IP": ip} if ip else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


# -- the row from a status --------------------------------------------------------------------------------------------

def test_the_row_from_the_recorded_status():
    b = brief(STATE["status"], skew=0.0)
    assert b["name"] == STATE["status"]["name"]
    assert b["cpu_pct"] == 38.0 and b["mem_pct"] == 44.0 and b["disk_pct"] == 12.5
    assert b["started"] == STATE["status"]["health"]["started"]
    # five dongles present, none of their jobs running (the recording's rtl_fm / trunk-recorder aren't installed)
    assert b["dongles"]["total"] == 5 and b["dongles"]["present"] == 5 and b["dongles"]["up"] == 0
    assert any(d.startswith("Roof 1: County P25") for d in b["dongles"]["down"])
    assert b["outbox"]["pending"] == 0 and b["outbox"]["oldest"] is None
    assert b["live"]["on"] is True and b["live"]["streams"] == 0
    assert "live_audio" in b["caps"]


def test_the_row_reads_running_jobs_a_backlog_and_survives_any_wrong_type():
    st = status()
    st["health"]["jobs"]["Paging 1"]["state"] = "ok"
    st["health"]["jobs"]["Fireground 1"]["state"] = "ok"
    st["health"]["recorder"]["state"] = "ok"
    st["radios"] = [dict(r, state="ok") if r["label"] == "County P25" else r for r in st["radios"]]
    st["outbox"] = dict(st["outbox"], pending=12, oldest=1000.0)
    b = brief(st, skew=5.0)
    assert b["dongles"]["up"] == 3                       # paging, fireground and the P25 (its radio row)
    assert b["outbox"] == {"pending": 12, "oldest": 1005.0, "stt_waiting": 0, "stt_lag_s": None}
    junk = {"health": {"cpu_pct": "x", "started": float("nan"), "jobs": []}, "sdr": {"sdrs": "no"},
            "outbox": {"pending": True}, "live_audio": [], "caps": "x", "version": 3, "radios": {}}
    j = brief(junk, skew=0.0)
    assert j["cpu_pct"] is None and j["started"] is None and j["dongles"]["total"] == 0
    assert j["outbox"]["pending"] == 0 and j["live"] is None and j["caps"] == [] and j["build"] == ""
    assert brief("not a status", 0.0)["dongles"]["total"] == 0


def test_behind_after_the_threshold_kept_across_a_restart_and_while_the_hub_moves_on(tmp_path):
    clock = Clock()
    mdb = MonitorDb(tmp_path / "hub.sqlite")
    v = StationView(mdb, clock=clock, behind_after=lambda: 900.0)
    v.observe("st-north", status(version={"build": OLD_BUILD}), hub_build=HUB_BUILD)
    assert "behind" not in v.row("st-north", HUB_BUILD)
    clock.t += 901
    v2 = StationView(mdb, clock=clock, behind_after=lambda: 900.0)     # the hub restarted (a deploy)
    v2.observe("st-north", status(version={"build": OLD_BUILD}), hub_build="c" * 40)    # ... on a newer build
    bh = v2.row("st-north", "c" * 40)["behind"]
    assert bh["since"] == 1_800_000_000.0 and bh["running"] == OLD_BUILD and bh["for_s"] == 901
    v2.observe("st-north", status(version={"build": "c" * 40}), hub_build="c" * 40)       # it updated
    r = v2.row("st-north", "c" * 40)
    assert "behind" not in r and r["build"] == "c" * 40 and json.loads(mdb.get(sv.META_BEHIND) or "{}") == {}


def test_error_lines_in_the_last_hour_once_per_batch(tmp_path):
    clock = Clock()
    v = StationView(clock=clock)
    v.seen("st-north", "own")
    assert v.row("st-north")["errors_1h"] is None               # no logs from it: unknown, not zero
    ms = int(clock.t * 1000)
    lines = [[ms - 1000, "sizeup", "error", "hub link: x"], [ms, "sizeup", "info", "ok"],
             [ms - 2 * 3600 * 1000, "sizeup", "error", "old"], [ms, "sizeup", "warning", "w"]]
    v.log_lines("st-north", lines, "batch-1")
    v.log_lines("st-north", lines, "batch-1")                     # sent again after a failed post: once
    v.log_lines("st-north", [[ms, "rtl_fm", "error", "e"]], "batch-2")
    assert v.row("st-north")["errors_1h"] == 2
    clock.t += 3601
    assert v.row("st-north")["errors_1h"] is None


def test_rows_are_bounded():
    v = StationView(clock=Clock())
    for i in range(sv.STATIONS_MAX + 5):
        v.seen(f"st-{i}", "own")
    assert len(v._st) == sv.STATIONS_MAX and v.row("st-0") == {}
    v.seen("", "own")
    v.seen("st-x", "status")                                      # a status token is no station's request
    assert v.row("st-x") == {}


# -- on the hub ------------------------------------------------------------------------------------------------------

@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_BUILD", HUB_BUILD)
    h = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id="t"))
    yield h
    h.close()


def test_the_existing_station_moves_to_its_own_token_and_is_never_refused_in_between(hub):
    """No lockout: on the shared token (as today), its own token added (the row says it's still on shared), on its
    own, the shared one retired. Every post in between is taken."""
    reg = hub.app.hub.stations
    body = {"at": 1.0, "status": status(id="t", version={"build": HUB_BUILD})}
    assert call(hub.url + "/api/station/state", "POST", body)[0] == 200
    own = reg.add("t", "Test")
    assert call(hub.url + "/api/station/state", "POST", body)[0] == 200       # still on the shared token: taken
    row = reg.panel(hub.app.hub.station_live)["stations"][0]
    assert row["live"]["via"] == "shared" and row["live"]["state"] == "online" and row["live"]["primary"] is True
    assert row["live"]["build"] == HUB_BUILD and row["live"]["hub_build"] == HUB_BUILD
    assert call(hub.url + "/api/station/state", "POST", body, token=own)[0] == 200
    assert reg.panel(hub.app.hub.station_live)["stations"][0]["live"]["via"] == "own"
    reg.retire_shared("casey", force=True)
    assert call(hub.url + "/api/station/state", "POST", body, token=own)[0] == 200
    assert call(hub.url + "/api/station/state", "POST", body)[1]["reason"] == "token_retired"


def test_the_shared_token_works_until_an_admin_retires_it(hub):
    reg = hub.app.hub.stations
    reg.add("t")
    for _ in range(3):
        assert call(hub.url + "/api/station/jobs?wait=0")[0] == 200
    assert reg.retired() is None                                      # nothing retires it but an admin
    with pytest.raises(st_mod.StationError):
        reg.retire_shared("casey")                                    # in use: asks first (force)


def test_a_second_station_gets_a_row_and_nothing_else(hub):
    """Refused (409 multi_station_off) as before; its status is read for its row only. It can't write the existing
    station's row or status by naming it."""
    reg = hub.app.hub.stations
    assert call(hub.url + "/api/station/state", "POST", {"at": 1.0, "status": status(id="t")})[0] == 200
    primary = dict(hub.app.hub.status)
    other = reg.add("st-b", "B")
    code, out = call(hub.url + "/api/station/state", "POST",
                     {"at": 1.0, "status": status(id="st-b", name="B side", version={"build": OLD_BUILD})}, token=other)
    assert code == 409 and out["reason"] == "multi_station_off"
    lv = hub.app.hub.station_live("st-b")
    assert lv["state"] == "refused" and lv["accepted"] is False and lv["build"] == OLD_BUILD and lv["name"] == "B side"
    assert hub.app.hub.status == primary                              # nothing of it applied
    # naming the existing station: still 409, and neither row takes it
    code, _ = call(hub.url + "/api/station/state", "POST",
                   {"at": 1.0, "status": status(id="t", name="Spoof", version={"build": "d" * 40})}, token=other)
    assert code == 409
    assert hub.app.hub.station_live("st-b")["name"] == "B side"
    assert hub.app.hub.station_live("t")["name"] == primary["name"] and hub.app.hub.status == primary


def test_failed_auth_is_limited_per_client_and_never_refuses_a_good_token(hub):
    logs: list[str] = []
    hub.app.hub.log = logs.append
    own = hub.app.hub.stations.add("t")
    bad = "sz1.t." + "Q" * 43
    url = hub.url + "/api/station/hello"
    codes = [post(url, None, bad, ip="198.51.100.7")[0] for _ in range(st_mod.FAIL_MAX + 5)]
    assert codes[:st_mod.FAIL_MAX] == [401] * st_mod.FAIL_MAX and set(codes[st_mod.FAIL_MAX:]) == {429}
    code, out = post(url, None, bad, ip="198.51.100.7")
    assert code == 429 and out["reason"] == "rate_limited" and "token" not in out["error"]
    # the same client with a good token, the shared one or its own: served
    assert post(url, None, own, ip="198.51.100.7") == (200, {"ok": True, "station": "t", "token": "own"})
    assert post(url, None, TOKEN, ip="198.51.100.7")[0] == 200
    assert post(url, None, bad, ip="203.0.113.9")[0] == 401           # another client: its own count
    assert all(bad not in m and own.split(".")[2] not in m for m in logs)
    assert len([m for m in logs if "refused" in m]) == 1               # once an hour per reason, the limited not at all


def test_no_token_or_hash_in_the_panel_or_the_log(hub):
    logs: list[str] = []
    hub.app.hub.log = logs.append
    reg = hub.app.hub.stations
    reg.log = logs.append
    own = reg.add("t", "Test")
    new = reg.rotate("t")
    for tok in (own, new):
        assert call(hub.url + "/api/station/state", "POST", {"at": 1.0, "status": status(id="t")}, token=tok)[0] == 200
    hub.app.hub.view.log_lines("t", [[int(Clock()() * 1000), "sizeup", "error", f"x {new}"]], "b1")
    pan = json.dumps(reg.panel(hub.app.hub.station_live))
    row = reg.row("t")
    for secret in (own, new, own.split(".")[2], new.split(".")[2], row["hash"], row["prev_status_hash"]):
        assert secret not in pan and all(secret not in m for m in logs)
    # the admin's GET /api/cad/stations (the hub's own wiring: cad.stations_live)
    people(hub.app.cad)
    code, body = CadApi(hub.app.cad).get("/api/cad/stations", "", Identity(email=CASEY))[:2]
    text = body.decode() if isinstance(body, bytes) else body
    assert code == 200 and json.loads(text)["stations"][0]["live"]["state"] == "online"
    assert new not in text and own not in text and row["hash"] not in text


def test_a_rename_of_the_shared_tokens_station_moves_its_row(hub):
    """Set id (the shared token's station renamed): the row, its errors and its behind clock follow, as its status does;
    stations_view lists it under the new id only."""
    body = {"at": 1.0, "status": status(id="t", version={"build": OLD_BUILD})}
    assert call(hub.url + "/api/station/state", "POST", body)[0] == 200
    hub.app.hub.view.log_lines("t", [[int(__import__("time").time() * 1000), "sizeup", "error", "x"]], "b1")
    hub.app.hub.stations.set_shared_id("st-renamed", by="casey", confirm=True)
    rows = hub.app.hub.stations_view()
    assert set(rows) == {"st-renamed"} and rows["st-renamed"]["build"] == OLD_BUILD
    assert rows["st-renamed"]["errors_1h"] == 1 and rows["st-renamed"]["state"] == "online"
    assert json.loads(hub.app.mdb.get(sv.META_BEHIND))["st-renamed"]["run"] == OLD_BUILD


def test_rotate_ends_the_old_token_only_once_the_station_itself_posts_on_the_new_one(hub):
    reg = hub.app.hub.stations
    old = reg.add("t")
    new = reg.rotate("t")
    assert call(hub.url + "/api/station/hello", token=new)[0] == 200          # an admin trying the new token
    assert call(hub.url + "/api/station/jobs?wait=0", token=old)[0] == 200    # the station, still on the old one
    assert call(hub.url + "/api/station/state", "POST", {"at": 1.0, "status": status(id="t")}, token=new)[0] == 200
    assert call(hub.url + "/api/station/jobs?wait=0", token=old)[1]["reason"] == "token_unknown"


def test_a_known_stations_revoked_token_is_always_told_why_and_the_station_says_so(hub):
    from sizeup.cloud.client import HubClient, HubError
    reg = hub.app.hub.stations
    gone = reg.add("st-gone")
    reg.revoke("st-gone")
    url = hub.url + "/api/station/hello"
    for _ in range(st_mod.FAIL_MAX + 5):
        post(url, None, "sz1.t." + "Q" * 43, ip="198.51.100.7")
    code, out = post(url, None, gone, ip="198.51.100.7")
    assert code == 401 and out["reason"] == "token_revoked"                  # never hidden behind the 429
    for _ in range(st_mod.FAIL_MAX + 1):
        post(url, None, "sz1.t." + "Q" * 43)                                  # (the station's client: no CF header here)
    c = HubClient(hub.url, "sz1.t." + "Q" * 43)
    with pytest.raises(HubError) as e:
        c.request("GET", "/api/station/hello")
    assert e.value.status == 429 and "rate_limited" in str(e.value) and "SIZEUP_STATION_TOKEN" in str(e.value)

