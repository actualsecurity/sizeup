"""A station enrolled under the wrong id is never silent, and the station adopted under a renamed id can move to its own
token (sizeup/cloud/stations.py claim, refused; sizeup/cloud/hub.py _other_station, station_live; docs/cloud.md
"Moving the existing station to its own token").

The trap: the hub's one station ("the slot") is the id an admin renamed it to (Set id); the station adopted that id at
runtime only, its [station] id still says the former one. Moved to its own token it restarts and first posts as the
former id. A token for the slot takes the former id as the slot (an alias an admin made); a token for any other id
is refused, counted, shown on its row and raised on Health. The outbox replays once and in order when it's fixed.

Every id, name and token here is made up."""

from __future__ import annotations

import time

from sizeup.cloud import stations as st_mod
from tests.test_cloud import HubRun, _traffic_event, bare, call, hub_cfg
from tests.test_station_identity import SHARED, refused, registry


def renamed(tmp_path):
    """station-a (its config) renamed to station-b, the slot: station-a an alias of it."""
    reg, clock, logs = registry(tmp_path, legacy_id="station-a")
    reg.set_shared_id("station-b")
    assert reg.legacy_id() == "station-b" and reg.aliases() == ["station-a"]
    return reg, clock, logs


# -- the registry ------------------------------------------------------------------------------------------------------

def test_the_slots_own_token_takes_its_former_id_as_the_slot(tmp_path):
    reg, _, _ = renamed(tmp_path)
    slot = reg.resolve(reg.add("station-b"))
    assert reg.claim(slot, "station-a") == "station-b"               # its config's former id: as the slot
    assert reg.claim(slot, "station-b") == "station-b" and reg.claim(slot, None) == "station-b"


def test_no_other_token_and_no_other_id_gets_the_alias(tmp_path):
    reg, _, _ = renamed(tmp_path)
    slot = reg.resolve(reg.add("station-b"))
    assert refused(reg.claim, slot, "station-c") == "id_mismatch"    # an id the admin never renamed from
    other = reg.resolve(reg.add("station-d"))
    assert refused(reg.claim, other, "station-a") == "id_mismatch"   # another station's token: never the alias
    assert refused(reg.claim, other, "station-b") == "id_mismatch"   # ... nor the slot
    # the former id with a token of its own (an admin enrolled the config's id too): that's another station's id now,
    # never taken from the slot's token; revoked, the alias is the slot's again
    former = reg.resolve(reg.add("station-a"))
    assert reg.primary(former) == "station-b" != former.id          # (the hub refuses it: multi_station_off)
    assert refused(reg.claim, slot, "station-a") == "id_mismatch"
    reg.revoke("station-a")
    assert reg.claim(slot, "station-a") == "station-b"


def test_without_a_rename_the_own_token_takes_no_other_id(tmp_path):
    reg, _, _ = registry(tmp_path, legacy_id="station-a")
    own = reg.resolve(reg.add("station-a"))
    assert reg.aliases() == [] and refused(reg.claim, own, "station-z") == "id_mismatch"


def test_refusals_are_counted_per_token_one_episode_while_they_keep_coming(tmp_path):
    reg, clock, _ = registry(tmp_path)
    assert reg.refusals() == {}
    reg.refused("station-c", "multi_station_off")
    clock.t += 5
    r = reg.refused("station-c", "id_mismatch", "station-a")
    assert r["n"] == 2 and r["total"] == 2 and r["said"] == "station-a"
    clock.t += 5
    r = reg.refused("station-c", "multi_station_off")              # the same episode: still the id mismatch
    assert r["reason"] == "id_mismatch" and r["said"] == "station-a" and r["n"] == 3
    assert reg.panel()["refusals"]["station-c"]["n"] == 3
    clock.t += st_mod.MISMATCH_HOLD_S + 1
    assert reg.refusals() == {}                                      # it stopped
    r = reg.refused("station-c", "token_revoked")
    assert r["n"] == 1 and r["total"] == 4 and r["since"] == clock.t


# -- the hub ---------------------------------------------------------------------------------------------------------

def _state(sid, config_id=None):
    return {"at": time.time(), "status": {"id": sid, "config_id": config_id or sid}}


def test_on_the_hub_a_wrong_id_token_is_refused_loudly_and_the_slot_token_works(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id="station-a"))
    try:
        reg, h = hub.app.hub.stations, hub.app.health
        reg.set_shared_id("station-b")                               # the slot; the station's config says station-a
        # the admin enrolled a display-ish id: every post refused, counted, on its row and on Health
        wrong = reg.add("station-display")
        for _ in range(3):
            code, out = call(hub.url + "/api/station/state", "POST", _state("station-a"), token=wrong)
            assert code == 409 and out["reason"] == "multi_station_off"
        rf = reg.refusals()["station-display"]
        assert rf["reason"] == "id_mismatch" and rf["said"] == "station-a" and rf["n"] == 3
        live = hub.app.hub.station_live("station-display")
        assert live["state"] == "refused" and live["refusal"]["said"] == "station-a"
        assert live["config_id"] == "station-a"                      # its row shows what its config says
        alerts, _ = h.conditions(h.model(), time.time())
        a = alerts["id_mismatch"]
        assert a["title"] == "Station rejected: id mismatch (station says station-a, token is station-display)"
        assert a["text"].startswith("3 post(s) refused since")
        # its logs (the 401 path) count in the same episode
        code, out = call(hub.url + "/api/station/logs", "POST", {"station": "station-a", "batch": "x", "lines": []},
                         token=wrong)
        assert code == 401 and out["reason"] == "id_mismatch" and reg.refusals()["station-display"]["n"] == 4
        # the config's id enrolled too: still not the slot
        cfg_tok = reg.add("station-a")
        code, out = call(hub.url + "/api/station/state", "POST", _state("station-a"), token=cfg_tok)
        assert code == 409 and reg.refusals()["station-a"]["reason"] == "multi_station_off"
        # revoked: said as such (and counted), nothing else changes
        reg.revoke("station-a")
        code, out = call(hub.url + "/api/station/state", "POST", _state("station-a"), token=cfg_tok)
        assert code == 401 and out["reason"] == "token_revoked"
        assert reg.refusals()["station-a"]["reason"] == "token_revoked"
        # the slot's token: the station's first post names its config's former id, taken as the slot, told to adopt it
        slot = reg.add("station-b")
        code, out = call(hub.url + "/api/station/state", "POST", _state("station-a"), token=slot)
        assert code == 200 and out["station"] == "station-b"
        assert hub.app.hub.station_live("station-b")["state"] == "online"
        assert "station-b" not in reg.refusals()
        # an id it never had, on the slot's token: still refused
        code, out = call(hub.url + "/api/station/state", "POST", _state("station-z"), token=slot)
        assert code == 401 and out["reason"] == "id_mismatch"
    finally:
        hub.close()


def test_the_outbox_held_during_the_refusal_goes_up_once_and_in_order_when_the_token_is_fixed(tmp_path):
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id="station-a"))
    try:
        reg = hub.app.hub.stations
        reg.set_shared_id("station-b")
        wrong, now = reg.add("station-display"), time.time()
        batch = {"epoch": "e1", "station": "station-a",
                 "events": [_traffic_event(1, "FG1-1", now), _traffic_event(2, "FG1-2", now + 3)]}
        code, _ = call(hub.url + "/api/station/events", "POST", batch, token=wrong)
        assert code == 409 and hub.app.hub.seq == 0                  # nothing applied, nothing acked: it stays queued
        slot = reg.add("station-b")
        assert bare(call(hub.url + "/api/station/events", "POST", batch, token=slot)[1]) == \
            {"ok": True, "acked": 2, "applied": 2}
        # an answer lost on the way: the station sends the batch again, applied once
        assert bare(call(hub.url + "/api/station/events", "POST", batch, token=slot)[1]) == \
            {"ok": True, "acked": 2, "applied": 0}
    finally:
        hub.close()


def test_a_forged_token_never_puts_a_refusal_on_a_stations_row(tmp_path):
    """Anyone can write sz1.<a station's id>.<anything>: refused (token_unknown) and logged, never on that row or
    Health. Only a token that proved itself (revoked) is."""
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id="station-a"))
    try:
        reg = hub.app.hub.stations
        good = reg.add("station-a")
        assert call(hub.url + "/api/station/state", "POST", _state("station-a"), token=good)[0] == 200
        forged = "sz1.station-a." + "Q" * 43
        for _ in range(3):
            code, out = call(hub.url + "/api/station/state", "POST", _state("station-a"), token=forged)
            assert code == 401 and out["reason"] == "token_unknown"
        assert reg.refusals() == {} and reg.panel()["refusals"] == {}
        live = hub.app.hub.station_live("station-a")
        assert "refusal" not in live and live["state"] == "online"
        h = hub.app.health
        silent = h.conditions(h.model(), time.time())[0].get("silent") or {}
        assert "refused" not in (silent.get("text") or "")
    finally:
        hub.close()


def test_the_refusal_alone_makes_a_row_refused(tmp_path):
    """A station never seen since the hub started (no accepted=False on its row): its revoked token's refusals alone
    turn its row "refused"."""
    hub = HubRun(hub_cfg(tmp_path, cloud_legacy_station_id="station-a"))
    try:
        reg = hub.app.hub.stations
        tok = reg.add("station-c")
        reg.revoke("station-c")
        assert hub.app.hub.station_live("station-c")["state"] == "never"
        code, out = call(hub.url + "/api/station/state", "POST", _state("station-c"), token=tok)
        assert code == 401 and out["reason"] == "token_revoked"
        live = hub.app.hub.station_live("station-c")
        assert "accepted" not in live
        assert live["state"] == "refused" and live["refusal"]["reason"] == "token_revoked" and live["refusal"]["n"] == 1
    finally:
        hub.close()
