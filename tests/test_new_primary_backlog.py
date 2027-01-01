"""Another station becomes the hub's (#1071): what its outbox holds from before the old one's Revoke is acked and dropped,
never applied as new. Every id and channel here is made up."""

from __future__ import annotations

import json
import time

import pytest

from sizeup.cloud.stations import META_BEFORE
from tests.test_cloud import HubRun, bare, call, enrol, hub_cfg, token_for
from tests.test_station_state import in_flight
from tests.test_station_view import status

STATE, EVENTS = "/api/station/state", "/api/station/events"
B, T = token_for("st-b"), token_for("t")


def run(tmp_path) -> HubRun:
    """A hub that records what it applies instead."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    h.applied = []
    h.app.apply = lambda kind, data, audio=None: h.applied.append(data["n"])
    return h


@pytest.fixture()
def hub(tmp_path):
    h = run(tmp_path)
    yield h
    h.close()


def ev(n: int, start: float | None, **kw) -> dict:
    data = {"n": n, **({"id": f"FG1-{int(start * 1000)}", "start": start} if start is not None else {})}
    return {"seq": n, "at": None if start is None else start + 3, "type": "page", "data": data, **kw}


def post(h, evs, token=B):
    code, out = call(h.url + EVENTS, "POST", {"epoch": "e1", "events": evs}, token=token)
    return code, bare(out)


def post_state(h, token=B, sid="st-b", clock=0.0, pending=5) -> int:
    st = status(id=sid)
    st["outbox"] = {**(st.get("outbox") or {}), "pending": pending}
    return call(h.url + STATE, "POST", {"at": time.time() + clock, "status": st}, token=token)[0]


def swap(h, old="t", ago=0.0) -> float:
    """The old station revoked (`ago` s ago) and deleted: when it was revoked."""
    reg = h.app.hub.stations
    reg.revoke(old)
    at = time.time() - ago
    reg._w("UPDATE stations SET revoked = ? WHERE id = ?", (at, old))
    reg.delete(old)
    return at


def refused(h):
    assert post(h, [ev(1, time.time() - 7200)])[0] == 409


def listening(h):
    h.app.hub.stations.listen("st-b")
    assert post_state(h) == 200


def stopped(h):
    listening(h)
    h.app.hub.stations.stop("st-b")


@pytest.mark.parametrize("route", [refused, listening, stopped])
@pytest.mark.parametrize("clock", [0.0, 7200.0, -7200.0])
def test_what_it_heard_before_is_dropped(hub, route, clock):
    """clock: how far its own is ahead. (A slow post reads as skew: no event just before the revoke here.)"""
    route(hub)
    at = swap(hub, ago=60)
    assert post_state(hub, clock=clock) == 200
    its = at + clock
    evs = [ev(1, its - 7200), ev(2, its - 90), ev(3, its + 5), ev(4, its - 300), ev(5, None), ev(6, its + 20)]
    assert post(hub, evs) == (200, {"ok": True, "acked": 6, "applied": 3})
    assert hub.applied == [3, 5, 6] and hub.app.hub.station("st-b").old == 3
    assert post(hub, evs)[1] == {"ok": True, "acked": 6, "applied": 0}


def test_exactly_at_the_revoke_it_is_applied(hub):
    refused(hub)
    at = swap(hub, ago=60)
    post_state(hub)
    me = hub.app.hub.station("st-b")
    me.skew = 0.0
    at = hub.app.hub.stations.primary_since("st-b")
    post(hub, [ev(1, at - 0.01), ev(2, at), ev(3, at + 0.01)])
    assert hub.applied == [2, 3]


def test_its_events_wait_for_its_clock(tmp_path):
    """Also after a takeover: the new process hasn't heard of its clock."""
    h = run(tmp_path)
    at = swap(h, ago=60)
    assert post(h, [ev(1, at - 90)])[0] == 503 and h.app.hub.station("st-b").seq == 0
    post_state(h)
    assert post(h, [ev(1, at - 90)])[1] == {"ok": True, "acked": 1, "applied": 0}
    h.close()
    h = run(tmp_path)
    assert post(h, [ev(2, at - 80)])[0] == 503
    assert post_state(h) == 200
    assert post(h, [ev(2, at - 80), ev(3, at + 8)])[1] == {"ok": True, "acked": 3, "applied": 1} and h.applied == [3]
    h.close()


def test_a_state_post_without_a_time_keeps_nothing_waiting(hub):
    at = swap(hub, ago=60)
    assert call(hub.url + STATE, "POST", {"status": status(id="st-b")}, token=B)[0] == 200
    assert post(hub, [ev(1, at - 7200)])[1]["applied"] == 1


def test_once_its_outbox_is_empty_all_it_hears_is_new(hub):
    """Its clock may be wrong later on (a PC that boots without the time): never dropped for that."""
    at = swap(hub, ago=60)
    post_state(hub)
    post(hub, [ev(1, at - 90)])
    assert hub.app.hub.stations.primary_since("st-b") is not None and hub.applied == []
    post_state(hub, pending=0)
    assert hub.app.hub.stations.primary_since("st-b") is None and hub.app.mdb.get(META_BEFORE, "") == ""
    assert post(hub, [ev(2, 1000.0)])[1]["applied"] == 1


def test_a_listeners_empty_outbox_says_nothing_before_it_is_the_primary(hub):
    hub.app.hub.stations.listen("st-b")
    post_state(hub, pending=0)
    at = swap(hub, ago=60)
    assert post(hub, [ev(1, at - 90)])[1]["applied"] == 0


def test_the_same_station_keeps_all_of_its_outbox(hub):
    """Renamed, on a new token, or added again after a delete."""
    reg, now = hub.app.hub.stations, time.time()
    reg.rename("t", "Elsewhere")
    reg.rotate("t")
    enrol(reg, T)
    reg._w("UPDATE stations SET hash = prev_hash WHERE id = 't'", ())
    assert post(hub, [ev(1, now - 7200)], token=T)[1]["applied"] == 1
    reg.revoke("st-b")
    swap(hub)
    enrol(reg, T)
    assert reg.primary_since("t") is None
    assert post(hub, [ev(1, now - 7200), ev(2, now - 7100)], token=T)[1] == {"ok": True, "acked": 2, "applied": 1}
    assert hub.applied == [1, 2]


def test_back_to_the_first_one_by_way_of_another(hub):
    """Each change counts from the revoke of the one before it."""
    reg = hub.app.hub.stations
    swap(hub, ago=600)
    post_state(hub)
    enrol(reg, T, primary=False)
    at = swap(hub, old="st-b", ago=60)
    post_state(hub, token=T, sid="t")
    assert post(hub, [ev(1, at - 300), ev(2, at + 5)], token=T)[1]["applied"] == 1 and hub.applied == [2]
    assert json.loads(hub.app.mdb.get(META_BEFORE))["was"] == ["st-b"]


def test_a_batch_under_way_at_the_delete(hub):
    """Let in as a listener's, and the hub's station by the time its body is read."""
    listening(hub)
    at = time.time()
    body = {"epoch": "e1", "events": [ev(1, at - 7200), ev(2, at + 5)]}
    code, out = in_flight(hub, "st-b", EVENTS, body, lambda: swap(hub))
    assert code == 200 and bare(out) == {"ok": True, "acked": 2, "applied": 1} and hub.applied == [2]
