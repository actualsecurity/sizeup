"""A revoked, deleted or unknown station's signal metrics never count on the hub (sizeup/cloud/stations.py
metrics_ignored, sizeup/cloud/metricstore.py ignored / forget_station): a stray id that posted floor records for the real
station's channels never makes the paging guard's "exactly one station reports it" (Insight.paging_levels) None, nor
shows beside the real one in the suggestions, sparks, shifts, the STT arrival stats or the Signal graphs; Delete
(#1113) removes its rows. Nothing is deleted at read time.

Every id, name and token here is made up."""

from __future__ import annotations

import json
import random
import time

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud import metricsinsight as mi
from sizeup.cloud import sttarrival
from sizeup.cloud.access import Identity
from sizeup.cloud.client import HubClient
from sizeup.cloud.metricstore import MetricsError, MetricStore
from sizeup.cloud.stations import Refused, StationError, StationRegistry
from sizeup.cloud.hubstore import MonitorDb
from tests.test_cad import make_cad
from tests.test_cloud import HubRun, hub_cfg
from tests.test_roles import CASEY, people
from tests.test_signal_insight import DAY, NOW, floor_minutes, transmissions

SHARED = "shared-station-token-0123456789"
REAL, STRAY = "station-a", "st-stray"


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def setup(tmp_path, legacy=REAL):
    reg = StationRegistry(MonitorDb(tmp_path / "hub.sqlite"), shared=SHARED, legacy_id=legacy, clock=Clock(),
                          log=lambda m: None)
    store = MetricStore(tmp_path / "metrics.sqlite", log=lambda m: None, clock=Clock())
    store.ignored = reg.metrics_ignored
    return reg, store, mi.Insight(store, clock=lambda: NOW, log=lambda m: None)


def put(store, station, subject, recs):
    recs = [dict(r, s=subject) for r in recs]
    for k in range(0, len(recs), 5000):
        store.ingest(station, recs[k:k + 5000])


def paging_week(store, station, subject="S2"):
    """A paging channel's week of floor records and pages, as the real station sends them."""
    put(store, station, subject, floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(9.5, 0.4),
                                               kind="paging"))
    put(store, station, subject, [dict(d, pc=1, tn=1) for d in transmissions(
        NOW - 7 * DAY, 7 * DAY, [random.Random(k).uniform(18, 26) for k in range(40)], kind="page")])


def stray_burst(store, subject="S2"):
    """What the stray id sent: an hour of floor records for the same channel (same dongle serial)."""
    put(store, STRAY, subject, floor_minutes(NOW - 3600, 60, q90=lambda k, r: r.gauss(9.5, 0.4), kind="paging"))


# -- the registry's word ----------------------------------------------------------------------------------------------

def test_a_revoked_deleted_or_unknown_station_is_ignored_and_the_real_ones_never_are(tmp_path):
    reg, _store, _ins = setup(tmp_path)
    reg.add(STRAY)
    assert not reg.metrics_ignored(STRAY)                     # an active own token: a station like any other
    assert not reg.metrics_ignored(REAL)                      # the shared token's station
    assert reg.metrics_ignored("st-never")                    # none of this hub's stations
    reg.revoke(STRAY)
    assert reg.metrics_ignored(STRAY)
    reg.add("st-own")
    assert not reg.metrics_ignored("st-own")
    # the shared token's station keeps counting while that token is in use, even with a revoked own token of its id
    reg.add(REAL)
    reg.revoke(REAL)
    assert not reg.metrics_ignored(REAL)


def test_a_hub_that_knows_no_station_yet_ignores_nothing(tmp_path):
    reg, _store, _ins = setup(tmp_path, legacy="")
    assert not reg.metrics_ignored("anything") and not reg.metrics_ignored("")


def test_a_former_id_of_the_shared_tokens_station_still_counts(tmp_path):
    reg, _store, _ins = setup(tmp_path)
    reg.set_shared_id("station-b", "admin@example.org", confirm=True)
    assert REAL in reg.aliases()
    assert not reg.metrics_ignored(REAL) and not reg.metrics_ignored("station-b")


# -- the paging guard and the rest of Insight ---------------------------------------------------------------------------

def test_a_revoked_stray_never_blinds_the_paging_guard(tmp_path):
    reg, store, ins = setup(tmp_path)
    paging_week(store, REAL)
    alone = ins.paging_levels("S2")
    assert alone is not None and alone["pages"] > 0           # one station reports it: the guard has its numbers
    reg.add(STRAY)
    stray_burst(store)
    assert {st for st, s in ins._live(NOW) if s == "S2"} == {REAL, STRAY}   # active: a station like any other
    reg.revoke(STRAY)
    assert {st for st, s in ins._live(NOW) if s == "S2"} == {REAL}
    assert ins.paging_levels("S2") == alone                   # the revoked one never counts
    assert [c["station"] for c in ins.squelch(NOW)["channels"]] == [REAL]
    assert {r["station"] for r in ins.spark(NOW)["subjects"]} == {REAL}
    assert {s["station"] for s in store.index()["series"]} == {REAL}
    assert {s["station"] for s in store.index(everyone=True)["series"]} == {REAL, STRAY}   # kept, never deleted
    q = store.query({"subject": ["S2"], "res": ["hour"]})       # the Signal graph: no "station: one of" any more
    assert q["station"] == REAL and q["stations"] == [REAL]
    assert store.query({"subject": ["S2"], "station": [STRAY], "res": ["raw"], "from": [str(NOW - 3600)],
                        "to": [str(NOW)]})["rows"]           # still there when asked for by its id


def test_an_unknown_ids_records_never_count_either(tmp_path):
    _reg, store, ins = setup(tmp_path)
    paging_week(store, REAL)
    alone = ins.paging_levels("S2")
    put(store, "st-unknown", "S2", floor_minutes(NOW - 3600, 60, kind="paging"))
    assert ins.paging_levels("S2") == alone


def test_a_revoked_stations_shifts_are_not_health_hints(tmp_path):
    reg, store, ins = setup(tmp_path)
    reg.add(STRAY)
    t = NOW - 3 * 3600
    put(store, STRAY, "FG1", floor_minutes(t - DAY, int(DAY // 60) + 3 * 60,
                                           q90=lambda k, r: r.gauss(5.0 if k < DAY // 60 else 9.2, 0.3)))
    put(store, STRAY, "FG1", [{"k": "ev", "at": t, "ev": "sdr", "d": "SDR 00000102 -> 00000105"}])
    assert [f["station"] for f in ins.turn()] == [STRAY] and len(ins.hints()) == 1
    reg.revoke(STRAY)
    assert ins.hints() == [] and ins.view("shifts")["shifts"] == []      # at once, before the next turn
    assert ins.turn() == []


def test_the_stt_arrival_stats_leave_a_revoked_station_out(tmp_path):
    reg, store, _ins = setup(tmp_path)
    reg.add(STRAY)
    rec = {"k": "stt_in", "s": "S2", "kind": "page"}
    store.ingest(REAL, [dict(rec, at=NOW - 60, delay=1.0)])
    store.ingest(STRAY, [dict(rec, at=NOW - 50, delay=30.0)])
    assert sttarrival.stats(store, NOW)["kinds"]["page"]["h1"]["n"] == 2
    reg.revoke(STRAY)
    out = sttarrival.stats(store, NOW)
    assert out["kinds"]["page"]["h1"]["n"] == 1 and out["kinds"]["page"]["h1"]["p95"] == 1.0


def test_a_registry_that_cant_be_read_counts_everything_as_before(tmp_path):
    _reg, store, _ins = setup(tmp_path)
    store.ingest(STRAY, [{"k": "floor", "s": "S2", "at": NOW - 60, "q90": 9.0}])

    def broken(sid):
        raise RuntimeError("hub.sqlite gone")
    store.ignored = broken
    assert {s["station"] for s in store.index()["series"]} == {STRAY}


# -- Delete (#1113) ---------------------------------------------------------------------------------------------------

def test_delete_is_for_a_revoked_station_only_and_its_token_stays_refused(tmp_path):
    reg, _store, _ins = setup(tmp_path)
    token = reg.add(STRAY)
    with pytest.raises(StationError, match="revoke it first"):
        reg.delete(STRAY)
    with pytest.raises(StationError, match="no station"):
        reg.delete("st-none")
    reg.revoke(STRAY)
    gone = []
    reg.on_delete = gone.append
    reg.delete(STRAY, "admin@example.org")
    assert reg.row(STRAY) is None and gone == [STRAY] and reg.panel()["stations"] == []
    with pytest.raises(Refused) as e:
        reg.resolve(token)
    assert e.value.reason == "token_revoked" and "deleted" in str(e.value)
    with pytest.raises(Refused) as e:                         # another token with its id: unknown, as any guess
        reg.resolve(f"sz1.{STRAY}." + "A" * 43)
    assert e.value.reason == "token_unknown"
    assert "hash" not in json.dumps(reg.panel())
    assert reg.metrics_ignored(STRAY)
    assert reg.pending_deletions() == [STRAY]
    with pytest.raises(StationError, match="still being removed"):
        reg.add(STRAY)                                        # never mixed with its old rows
    reg.deletion_done(STRAY)
    reg.add(STRAY)                                            # the id given to a new station: it counts from now on
    assert not reg.metrics_ignored(STRAY) and STRAY not in reg.deleted()


def test_forget_station_removes_all_its_rows_in_chunks_and_nothing_else(tmp_path):
    _reg, store, _ins = setup(tmp_path)
    paging_week(store, REAL)
    stray_burst(store)
    store.ingest(STRAY, [{"k": "ev", "s": "S2", "at": NOW - 100, "ev": "sdr", "d": "SDR 00000102"}])
    store.maintain(NOW)                                       # its hourly rollups too
    before = {t: store._read(f"SELECT COUNT(*) FROM {t} WHERE station = ?", (REAL,))[0][0]
              for t in ("raw", "events", "hourly", "series")}
    assert store._read("SELECT COUNT(*) FROM hourly WHERE station = ?", (STRAY,))[0][0] > 0
    n = store.forget_station(STRAY, chunk=7)
    assert n > 60
    for t in ("raw", "events", "hourly", "series"):
        assert store._read(f"SELECT COUNT(*) FROM {t} WHERE station = ?", (STRAY,))[0][0] == 0
        assert store._read(f"SELECT COUNT(*) FROM {t} WHERE station = ?", (REAL,))[0][0] == before[t]
    assert store.forget_station(STRAY) == 0
    with pytest.raises(MetricsError, match="count"):
        store.forget_station(REAL)                            # a counted station's rows: never
    assert store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (REAL,))[0][0] == before["raw"]
    stray_burst(store)
    store.may_write = lambda: False
    from sizeup import fence as fence_mod
    with pytest.raises(fence_mod.FencedWrite):
        store.forget_station(STRAY)


def test_the_hub_ignores_a_revoked_stray_and_the_cards_delete_removes_its_metrics(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id=REAL))
    try:
        app = hub.app
        reg, store = app.hub.stations, app.metric_store
        assert store.ignored == reg.metrics_ignored             # wired at the start
        now = time.time()
        recs = [{"k": "floor", "s": "S2", "at": now - 120 + k, "q90": 9.1, "kind": "paging"} for k in range(3)]
        stray = HubClient(hub.url, reg.add(STRAY))
        assert stray.request("POST", "/api/station/metrics", {"station": STRAY, "records": recs})["accepted"] == 3
        assert {s["station"] for s in store.index()["series"]} == {STRAY}
        reg.revoke(STRAY)
        assert store.index()["series"] == []
        cad = make_cad(tmp_path / "cad")
        people(cad)
        cad.stations = reg
        code, body, _t = CadApi(cad).post("/api/cad/stations", json.dumps({"action": "delete", "id": STRAY}).encode(),
                                          Identity(email=CASEY))
        assert code == 200 and json.loads(body) == {"ok": True, "id": STRAY} and reg.row(STRAY) is None
        deadline = time.time() + 10
        while store.index(everyone=True)["series"] and time.time() < deadline:
            time.sleep(0.05)
        assert store.index(everyone=True)["series"] == []       # its rows gone, in the background
        assert store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (STRAY,))[0][0] == 0
    finally:
        hub.close()


def test_the_card_offers_delete_for_a_revoked_station():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "sizeup/web/static/stations.js").read_text()
    assert 'action: "delete"' in js and "revoke it first" not in js


def test_delete_never_takes_the_shared_tokens_live_station(tmp_path):
    """The review's probe: after a shared -> own migration attempt, a revoked own token with the shared token's id (or a
    former id of it) while the shared token is in use: Delete refused, its rows and the paging guard untouched."""
    reg, store, ins = setup(tmp_path)
    paging_week(store, REAL)
    alone = ins.paging_levels("S2")
    rows = store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (REAL,))[0][0]
    reg.add(REAL)
    reg.revoke(REAL)
    with pytest.raises(StationError, match="shared token's station"):
        reg.delete(REAL)
    reg.set_shared_id("station-b", "admin@example.org", confirm=True)      # REAL is now a former id (an alias)
    with pytest.raises(StationError, match="shared token's station"):
        reg.delete(REAL)
    assert reg.row(REAL) is not None and reg.pending_deletions() == []
    assert store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (REAL,))[0][0] == rows
    reg.set_shared_id(REAL, "admin@example.org", confirm=True)
    assert ins.paging_levels("S2") == alone
    reg.retire_shared(force=True)                             # the shared token retired: then it's an ordinary revoked one
    reg.delete(REAL)
    assert reg.pending_deletions() == [REAL]


def test_forget_station_takes_the_exact_id_only(tmp_path):
    _reg, store, _ins = setup(tmp_path)
    stray_burst(store)
    put(store, "st-stray-2", "S2", floor_minutes(NOW - 3600, 30, kind="paging"))
    put(store, "st-stra", "S2", floor_minutes(NOW - 3600, 20, kind="paging"))
    store.forget_station(STRAY)
    left = dict(store._read("SELECT station, COUNT(*) FROM raw GROUP BY station"))
    assert left == {"st-stray-2": 30, "st-stra": 20}


def test_a_deletion_cut_short_is_resumed_by_the_janitor_and_blocks_a_re_add_until_then(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id=REAL))
    try:
        app = hub.app
        reg, store = app.hub.stations, app.metric_store
        reg.add(STRAY)
        now = time.time()
        store.ingest(STRAY, [{"k": "floor", "s": "S2", "at": now - 120 + k, "q90": 9.1} for k in range(5)])
        store.ingest(REAL, [{"k": "floor", "s": "S2", "at": now - 120 + k, "q90": 9.0} for k in range(5)])
        reg.revoke(STRAY)
        reg.on_delete = None                                  # the hub stopped before its thread ran (a failover)
        reg.delete(STRAY)
        assert reg.pending_deletions() == [STRAY]
        with pytest.raises(StationError, match="still being removed"):
            reg.add(STRAY)
        assert store.index()["series"] and {s["station"] for s in store.index()["series"]} == {REAL}   # ignored meanwhile
        store.may_write = lambda: False                       # a standby's turn: nothing, still pending
        assert app.resume_station_deletions() == 0 and reg.pending_deletions() == [STRAY]
        store.may_write = lambda: True
        app.metrics_turn()                                    # the leader's janitor
        assert reg.pending_deletions() == []
        assert {s["station"] for s in store.index(everyone=True)["series"]} == {REAL}
        reg.add(STRAY)                                        # now the id may be a new station's: nothing old under it
        assert store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (STRAY,))[0][0] == 0
        assert store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (REAL,))[0][0] == 5
    finally:
        hub.close()


def test_a_pending_deleted_id_cant_become_the_shared_tokens_station(tmp_path):
    reg, store, _ins = setup(tmp_path)
    reg.add(STRAY)
    stray_burst(store)
    reg.revoke(STRAY)
    reg.delete(STRAY)
    with pytest.raises(StationError, match="still being removed"):
        reg.set_shared_id(STRAY, "admin@example.org", confirm=True)
    assert reg.legacy_id() == REAL and reg.metrics_ignored(STRAY)
    reg.deletion_done(STRAY)
    reg.set_shared_id(STRAY, "admin@example.org", confirm=True)       # once its rows are gone: an ordinary rename
    assert reg.legacy_id() == STRAY


def test_forget_station_asks_again_before_each_chunk(tmp_path):
    _reg, store, _ins = setup(tmp_path)
    stray_burst(store)                                        # 60 raw rows
    asked = []

    def ignored(sid):                                         # counted again after the second chunk (a racing change)
        asked.append(sid)
        return len(asked) <= 2
    store.ignored = ignored
    with pytest.raises(MetricsError, match="count"):
        store.forget_station(STRAY, chunk=10)
    assert store._read("SELECT COUNT(*) FROM raw WHERE station = ?", (STRAY,))[0][0] == 40   # two chunks, no more


def test_a_backlog_is_removed_a_few_chunks_a_turn(tmp_path):
    _reg, store, _ins = setup(tmp_path)
    stray_burst(store)
    assert store.forget_station(STRAY, chunk=10, max_chunks=3) == 30 and store.holds(STRAY)
    calls = 1
    while store.holds(STRAY) and calls < 10:
        store.forget_station(STRAY, chunk=10, max_chunks=3)
        calls += 1
    assert not store.holds(STRAY) and calls == 3                      # 60 raw + its series row: 7 chunks, 3 a call


def test_the_janitor_resumes_a_backlog_over_turns(tmp_path, monkeypatch):
    from sizeup.cloud import hub as hub_mod
    from sizeup.cloud import metricstore as ms
    monkeypatch.setattr(hub_mod, "RESUME_CHUNKS", 1)
    monkeypatch.setattr(ms, "RENAME_CHUNK", 2)
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id=REAL))
    try:
        app = hub.app
        reg, store = app.hub.stations, app.metric_store
        reg.add(STRAY)
        now = time.time()
        store.ingest(STRAY, [{"k": "floor", "s": "S2", "at": now - 120 + k, "q90": 9.1} for k in range(5)])
        reg.revoke(STRAY)
        reg.on_delete = None
        reg.delete(STRAY)
        turns = 0
        while reg.pending_deletions() and turns < 20:
            app.resume_station_deletions()
            turns += 1
        assert reg.pending_deletions() == [] and not store.holds(STRAY) and turns > 3
    finally:
        hub.close()


def test_pooled_stations_and_a_revoked_stray_at_once(tmp_path):
    """#1133 pools the toned pages of every station reporting a channel (a station with weak ones pulls the Open ceiling
    down; one with none changes nothing). A revoked stray's pages are never in the pool: an active second station's
    weak pages pull it down, the same station revoked leaves the real station's ceiling alone."""
    reg, store, ins = setup(tmp_path)
    floor = floor_minutes(NOW - 7 * DAY, 7 * 1440, q90=lambda k, r: r.gauss(5.0, 0.3), kind="paging")
    put(store, REAL, "S2", floor)
    put(store, REAL, "S2", [dict(d, pc=1, tn=1) for d in transmissions(NOW - 7 * DAY, 7 * DAY, [31.0] * 12,
                                                                        kind="page")])
    alone = ins.paging_levels("S2")
    assert alone["pages"] == 12 and alone["open_ceiling"] == 22.0
    reg.add(STRAY)
    put(store, STRAY, "S2", floor_minutes(NOW - 2 * DAY, 2 * 1440, q90=lambda k, r: r.gauss(5.0, 0.3), kind="paging"))
    put(store, STRAY, "S2", [dict(d, pc=1, tn=1) for d in transmissions(NOW - 2 * DAY, 2 * DAY, [30.0] * 8 + [7.7],
                                                                         kind="page", seed=5)])
    pooled = ins.paging_levels("S2")
    assert pooled["pages"] == 21 and pooled["page_min"] == 7.7 and pooled["open_ceiling"] < alone["open_ceiling"]
    reg.revoke(STRAY)
    assert ins.paging_levels("S2") == alone                   # its weak pages out of the pool: the real ceiling holds
    put(store, "st-once", "S2", [dict(floor[-1], at=NOW - 3 * 3600)])     # an unknown id seen once: nothing either
    assert ins.paging_levels("S2") == alone


def test_a_process_without_the_shared_token_still_never_deletes_its_station(tmp_path):
    """The CLI run without SIZEUP_STATION_TOKEN: its registry has no shared token, but hub.sqlite says the hub's shared
    token is in use (its last used), so Delete of that token's station (or a former id) is refused there too."""
    reg, _store, _ins = setup(tmp_path)
    reg.add(REAL)
    reg.revoke(REAL)
    reg.touch(reg.resolve(SHARED))                            # the hub saw the shared token (written to hub.sqlite)
    cli = StationRegistry(MonitorDb(tmp_path / "hub.sqlite"), shared="", legacy_id=REAL, clock=Clock(),
                          log=lambda m: None)
    with pytest.raises(StationError, match="shared token's station"):
        cli.delete(REAL)
    assert cli.row(REAL) is not None and cli.pending_deletions() == []
    reg.retire_shared(force=True)                             # retired (the hub): an ordinary revoked station then
    cli.delete(REAL)
    assert cli.pending_deletions() == [REAL]


def test_a_delete_racing_the_janitors_deletion_done_keeps_both(tmp_path):
    """delete (an admin's request) and deletion_done (the janitor's thread) both rewrite meta station_deleted: neither
    may drop the other's change (a lost pending entry would let the id be added again over its old rows)."""
    import threading
    reg, _store, _ins = setup(tmp_path)
    for sid in ("st-one", "st-two"):
        reg.add(sid)
        reg.revoke(sid)
    reg.delete("st-one")
    read, go = threading.Event(), threading.Event()
    real = reg.deleted

    def slow():                                               # the janitor's read, then a pause before its write
        d = real()
        if threading.current_thread().name == "janitor":
            read.set()
            go.wait(5)
        return d
    reg.deleted = slow
    t1 = threading.Thread(target=reg.deletion_done, args=("st-one",), name="janitor")
    t1.start()
    assert read.wait(5)
    t2 = threading.Thread(target=reg.delete, args=("st-two",), name="admin")
    t2.start()
    time.sleep(0.2)
    go.set()
    t1.join(5)
    t2.join(5)
    reg.deleted = real
    assert reg.pending_deletions() == ["st-two"] and set(reg.deleted()) == {"st-one", "st-two"}
