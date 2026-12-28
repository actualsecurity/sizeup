"""What a rename made by an older hub left behind still works (sizeup/cloud/stations.py "What renames left behind";
docs/cloud.md "Former ids"): that hub could give its station another id. The former ids are still taken from the
station's own token, the station adopts the current one, unfinished moves of its signal metrics still finish, and a
station refused as another id is a Health alert of its own.

Every id, name and token here is made up. The metrics are the real FG1 capture's (tests/fixtures/fg1)."""

from __future__ import annotations

import json
import time

import pytest

from sizeup.cloud import health as health_mod
from sizeup.cloud import stations as st_mod
from tests.test_cloud import HubRun, call, hub_cfg, station_cfg, token_for
from tests.test_station_identity import refused, registry
from tests.test_station_metrics import T0, fg1_segment, floors, store


def old_rename(reg, old: str, new: str) -> None:
    """hub.sqlite as the hub before this one left it after a rename (meta: the record, the former ids, the moves)."""
    m = reg.mdb
    was = [a for a in m.get(st_mod.META_ALIASES, "").split("\n") if a and a != new]
    moves = json.loads(m.get(st_mod.META_RENAMES, "") or "[]")
    m.put(st_mod.META_LEGACY, new)
    m.put(st_mod.META_ALIASES, "\n".join([*was, old]))
    m.put(st_mod.META_RENAMES, json.dumps([*moves, {"from": old, "to": new, "at": round(reg.clock(), 3)}]))


# -- the registry ------------------------------------------------------------------------------------------------------

def test_the_former_ids_are_taken_from_the_primarys_own_token_alone(tmp_path):
    reg, _, _ = registry(tmp_path)
    own = reg.resolve(reg.add("station-b"))
    old_rename(reg, "station-a", "station-b")
    assert reg.primary_id() == "station-b"
    assert reg.claim(own, "station-a") == "station-b"                # its config still says station-a: as b
    assert reg.claim(own, "station-b") == "station-b" and reg.claim(own, None) == "station-b"
    assert refused(reg.claim, own, "station-c") == "id_mismatch"     # an id it never had
    other = reg.resolve(reg.add("station-d"))
    assert refused(reg.claim, other, "station-a") == "id_mismatch"   # another station's token takes none
    reg.add("station-a")                                             # the former id enrolled: that station's now
    assert refused(reg.claim, own, "station-a") == "id_mismatch"


def test_the_former_ids_go_once_the_station_is_reconfigured(tmp_path):
    reg, clock, logs = registry(tmp_path)
    reg.add("station-c")
    old_rename(reg, "station-a", "station-b")
    old_rename(reg, "station-b", "station-c")
    assert reg.aliases() == ["station-a", "station-b"] == reg.panel()["aliases"]
    reg.reconfigured("station-c", "station-a")                       # its config says an old one: kept
    clock.t += st_mod.ALIAS_DROP_S + 1
    reg.reconfigured("station-c", "station-a")
    reg.reconfigured("station-c", "station-c")                       # both the current one: the clock starts
    clock.t += st_mod.ALIAS_DROP_S / 2
    reg.reconfigured("station-a", "station-c")                       # a former one again (in flight): starts over
    reg.reconfigured("station-c", "station-c")
    clock.t += st_mod.ALIAS_DROP_S - 1
    reg.reconfigured("station-c", "station-c")
    assert reg.aliases() == ["station-a", "station-b"]
    clock.t += 2
    reg.reconfigured("station-c", "station-c")                       # an hour of it: dropped
    assert reg.aliases() == [] and any("is reconfigured" in m for m in logs)


def test_unfinished_moves_follow_chains_and_never_take_the_primarys_or_an_own_tokens_rows(tmp_path):
    reg, clock, _ = registry(tmp_path)
    reg.add("station-c")
    old_rename(reg, "station-a", "station-b")
    at1 = clock.t
    clock.t += 60
    old_rename(reg, "station-b", "station-c")
    assert reg.moves() == {"station-a": ("station-c", at1), "station-b": ("station-c", clock.t)}
    reg.add("station-a")                                             # an own-token station reuses a former id later
    assert set(reg.moves()) == {"station-b"}                         # its rows are its own: never moved away
    reg.revoke("station-a")
    assert set(reg.moves()) == {"station-a", "station-b"}


def test_id_mismatch_refusals_are_one_episode_while_they_keep_coming(tmp_path):
    reg, clock, _ = registry(tmp_path)
    assert reg.mismatch() is None
    first = reg.mismatched("station-a", "station-b")
    clock.t += 5
    m = reg.mismatched("station-a", "station-b")
    assert m["since"] == first["since"] and m["n"] == 2 and reg.panel()["mismatch"]["said"] == "station-a"
    clock.t += st_mod.MISMATCH_HOLD_S + 1
    assert reg.mismatch() is None                                    # it stopped
    assert reg.mismatched("station-a", "station-b")["since"] == clock.t      # a new episode


# -- the metrics move with the id --------------------------------------------------------------------------------------

def test_the_metrics_move_to_the_new_id_merging_what_both_have(tmp_path):
    s, clock = store(tmp_path)
    s.ingest("station-a", floors(T0, [1.0, 2.0, 3.0]) + [{"k": "ev", "s": "FG1", "at": T0 + 30, "ev": "gain", "d": "x"}])
    s.ingest("station-b", floors(T0 + 180, [9.0]))                   # it posted under the new id already (same hour)
    s.maintain()
    assert s.rename_station("station-a", "station-b") == 4           # 3 raw + 1 event (the hour's rollups: b has it)
    s.maintain()                                                     # the hour both had: rolled again from raw
    assert {x["station"] for x in s.index()["series"]} == {"station-b"}
    q = s.query({"subject": "FG1", "from": T0, "to": T0 + 3600, "res": "hour", "metric": "idle_q90"})
    assert q["station"] == "station-b" and q["rows"][0]["n"] == 4 and q["rows"][0]["hi"] == 9.0
    assert [e["ev"] for e in q["events"]] == ["gain"]
    assert s.query({"subject": "FG1", "from": T0, "to": T0 + 3600, "res": "raw"})["station"] == "station-b"
    assert s.rename_station("station-a", "station-b") == 0           # nothing left under the old id
    empty, _ = store(tmp_path / "none")
    assert empty.rename_station("station-a", "station-b") == 0 and not (tmp_path / "none" / "metrics.sqlite").exists()


# -- end to end --------------------------------------------------------------------------------------------------------

def test_a_station_configured_with_a_former_id_is_taken_and_adopts_the_current_one(tmp_path):
    import threading

    from sizeup.app import make_app
    from sizeup.cloud.client import HubClient
    tok = token_for("station-b")
    hub = HubRun(hub_cfg(tmp_path, cloud_token=tok))
    old_rename(hub.app.hub.stations, "station-a", "station-b")
    st = make_app(station_cfg(tmp_path, hub.url, station_id="station-a", cloud_token=tok))   # threads not started
    try:
        reg = hub.app.hub.stations
        client = HubClient(hub.url, tok)
        seg = fg1_segment()
        seg.start, seg.end = time.time() - 15, time.time() - 3
        st.metrics.tx("FG1", "voice", seg)                           # the real FG1 transmission's numbers
        out = client.request("POST", "/api/station/state", {"at": time.time(), "status": st.link.status(False)})
        assert out["station"] == "station-b" and hub.app.hub.status["id"] == "station-b"
        code, out = call(hub.url + "/api/station/events", "POST",
                         {"epoch": "e1", "station": "station-a", "events": []}, token=tok)
        assert code == 200, out
        t = threading.Thread(target=st.link._state, daemon=True)     # its state thread adopts the id
        t.start()
        deadline = time.time() + 15
        while st.link.station_id != "station-b" and time.time() < deadline:
            time.sleep(0.05)
        st.link._stop.set()
        t.join(15)
        assert st.link.station_id == "station-b" and st.link.logs.station == "station-b"
        link = st.link.metrics_link
        assert link.station == "station-b"
        link._next = 0.0
        link.step(client)
        link.step(client, now=time.time() + 1)
        assert link.error == "" and {x["station"] for x in hub.app.metric_store.index()["series"]} == {"station-b"}
        assert reg.aliases() == ["station-a"]                        # its config still says station-a
        code, out = call(hub.url + "/api/station/state", "POST",
                         {"at": time.time(), "status": {"id": "station-z"}}, token=tok)
        assert code == 401 and out["reason"] == "id_mismatch"
    finally:
        st.link.stop()
        hub.close()


def test_a_station_refused_for_its_id_is_a_health_alert_naming_both_ids_logged_once_a_minute(tmp_path):
    logs: list[str] = []
    hub = HubRun(hub_cfg(tmp_path, cloud_token=token_for("station-b")))
    hub.app.hub.log = logs.append
    try:
        h = hub.app.health
        assert "id_mismatch" not in h.conditions(h.model(), time.time())[0]
        call(hub.url + "/api/station/state", "POST", {"at": time.time(), "status": {"id": "station-a"}}, token=token_for("station-b"))
        assert "id_mismatch" not in h.conditions(h.model(), time.time())[0]      # one post in flight: no episode
        assert health_mod.NOTIFY_AFTER["id_mismatch"] == health_mod.MISMATCH_NOTIFY_S >= 30    # pushed only if it lasts
        for _ in range(2):
            code, out = call(hub.url + "/api/station/state", "POST", {"at": time.time(), "status": {"id": "station-a"}}, token=token_for("station-b"))
            assert code == 401 and out["reason"] == "id_mismatch"
        alerts, _ = h.conditions(h.model(), time.time())
        a = alerts["id_mismatch"]
        assert a["severity"] == "critical"
        assert a["title"] == "Station rejected: id mismatch (station says station-a, token is station-b)"
        said = [m for m in logs if "id_mismatch" in m]
        assert said == ["hub: station request refused: id_mismatch (station station-b): the station says station-a, "
                        "the token is station-b"]
        assert "id_mismatch" in health_mod.HUB_OWN and "id_mismatch" in health_mod.MUTE_TIMED_ONLY
        mismatch = hub.app.hub.stations.panel()["mismatch"]
        assert mismatch["said"] == "station-a" and mismatch["token"] == "station-b"
        hub.app.hub._refused_said[("id_mismatch", "station-b")] -= 61   # a minute on: said again
        call(hub.url + "/api/station/state", "POST", {"at": time.time(), "status": {"id": "station-a"}}, token=token_for("station-b"))
        assert len([m for m in logs if "id_mismatch" in m]) == 2
    finally:
        hub.close()


def test_a_spooled_log_batch_is_stamped_with_the_station_id_when_sent(tmp_path):
    from sizeup.cloud import logship
    from tests.test_station_logs import shipper
    s, c = shipper(tmp_path)
    s.station = "station-a"
    s.step()
    s.now[0] += logship.BATCH_S
    s.spool(force=True)                                              # spooled as station-a, then the hub renames it
    s.station = "station-b"                                          # (StationLink.adopt)
    while s._batches():
        assert s.send(s.now[0]) == "sent"
    assert c.sent and all(b["station"] == "station-b" and b["batch"].startswith("station-b-") for _, b in c.sent)


def test_the_metrics_move_in_chunks_and_again_after_a_takeover_restores_an_older_copy(tmp_path):
    s, clock = store(tmp_path)
    s.ingest("station-a", floors(T0, list(range(1, 8))) + floors(T0 + 3600, [5.0, 6.0]))
    s.maintain()
    whole, _ = store(tmp_path / "whole")
    whole.ingest("station-a", floors(T0, list(range(1, 8))) + floors(T0 + 3600, [5.0, 6.0]))
    whole.maintain()
    assert s.rename_station("station-a", "station-b", chunk=2) == whole.rename_station("station-a", "station-b")
    q = {"subject": "FG1", "from": T0, "to": T0 + 7200, "res": "hour", "metric": "idle_q90"}
    assert s.query(q)["rows"] == whole.query(q)["rows"] and s.query(q)["station"] == "station-b"
    # the hub: the renames in hub.sqlite applied to a store that came back from a copy made before the rename
    hub = HubRun(hub_cfg(tmp_path / "hub", cloud_token=token_for("station-b")))
    try:
        reg, ms = hub.app.hub.stations, hub.app.metric_store
        now = (time.time() // 3600 - 2) * 3600
        assert ms.ingest("station-a", floors(now, [1.0]))["accepted"] == 1
        old_rename(reg, "station-a", "station-b")                    # as the hub before this left it: not moved yet
        ms._next_upload = time.time() + 9999
        assert hub.app.apply_station_renames() == 1                  # the janitor's turn
        assert {x["station"] for x in ms.index()["series"]} == {"station-b"} and ms._next_upload <= time.time()
        ms.ingest("station-a", floors(now - 600, [2.0]))             # a restored copy's pre-rename rows
        assert hub.app.apply_station_renames() == 1
        assert {x["station"] for x in ms.index()["series"]} == {"station-b"}
        assert hub.app.apply_station_renames() == 0                  # nothing left: an index lookup per table
    finally:
        hub.close()


def test_a_move_cut_off_after_its_last_chunk_still_moves_the_series_on_the_next_turn(tmp_path, monkeypatch):
    """The rows move in chunks, the series (what the graphs list) after them: a task that loses the lead or dies in
    between leaves no row under the old id, only its series."""
    s, _ = store(tmp_path)
    s.ingest("station-a", floors(T0, [1.0, 2.0, 3.0]))
    s.maintain()
    rows = s._read("SELECT COUNT(*) FROM raw")[0][0]

    class Cut(Exception):
        pass
    open_db, moved = s._open, []

    def cut_after_the_rows():
        db = open_db()
        left = sum(db.execute(f"SELECT COUNT(*) FROM {t} WHERE station = 'station-a'").fetchone()[0]
                   for t in ("raw", "events", "hourly"))
        if not left:
            raise Cut()
        moved.append(left)
        return db
    monkeypatch.setattr(s, "_open", cut_after_the_rows)
    with pytest.raises(Cut):
        s.rename_station("station-a", "station-b", chunk=2)
    monkeypatch.undo()
    assert moved and {x["station"] for x in s.index()["series"]} == {"station-a"}
    s.rename_station("station-a", "station-b", chunk=2)
    assert {x["station"] for x in s.index()["series"]} == {"station-b"}
    assert s._read("SELECT COUNT(*) FROM raw")[0][0] == rows


def test_only_rows_from_before_the_rename_move_and_a_later_one_under_the_old_id_stays(tmp_path):
    s, clock = store(tmp_path)
    cut = T0 + 1800                                                  # renamed half way through the hour
    s.ingest("station-a", floors(T0, [1.0, 2.0, 3.0]) + floors(cut + 60, [7.0, 8.0])     # (the later ones: another
             + [{"k": "ev", "s": "FG1", "at": T0 + 30, "ev": "gain", "d": "x"},          # token reusing station-a)
                {"k": "ev", "s": "FG1", "at": cut + 90, "ev": "gain", "d": "y"}]
             + floors(T0 - 3600, [4.0]))
    s.maintain()
    assert s.rename_station("station-a", "station-b", chunk=2, before=cut) > 0
    s.maintain()
    raw = lambda st: [r["at"] for r in s.query({"subject": "FG1", "station": st, "from": T0 - 3600, "to": T0 + 3600,
                                                "res": "raw", "kind": "floor"})["rows"]]
    assert raw("station-a") == [cut + 60, cut + 120]                 # after the rename: stays where it was posted
    assert raw("station-b") == [T0 - 3600, T0, T0 + 60, T0 + 120]
    ev = lambda st: [e["detail"] for e in s.query({"subject": "FG1", "station": st, "from": T0 - 3600, "to": T0 + 3600,
                                              "res": "raw"})["events"] if e.get("ev") == "gain"]
    assert ev("station-a") == ["y"] and ev("station-b") == ["x"]
    hour = lambda st: {r["hour"] if "hour" in r else r["at"]: r["n"] for r in s.query(
        {"subject": "FG1", "station": st, "from": T0 - 3600, "to": T0 + 3600, "res": "hour", "metric": "idle_q90"})["rows"]}
    assert sum(hour("station-a").values()) == 2 and sum(hour("station-b").values()) == 4   # the split hour rolled again
    spans = {(x["station"], x["kind"]): (x["first"], x["last"]) for x in s.index()["series"]}
    assert spans[("station-a", "floor")][0] == cut + 60 and spans[("station-b", "floor")] == (T0 - 3600, T0 + 120)
    assert s.rename_station("station-a", "station-b", before=cut) == 0   # again (every janitor turn): nothing more


def test_the_rollups_wait_while_a_move_runs(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_token=token_for("station-a")))
    try:
        hub.app._renaming.acquire()                                  # a move in progress
        try:
            assert hub.app.metrics_turn() is None                    # no maintain() on half-moved rows
        finally:
            hub.app._renaming.release()
        assert hub.app.metrics_turn() is not None
    finally:
        hub.close()
