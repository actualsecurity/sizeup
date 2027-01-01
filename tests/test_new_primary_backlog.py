"""Another station becomes the hub's (#1071): what its outbox holds from before the old one's Revoke (or, if that was
silent by then, from before it was last heard) is acked and dropped, never applied as new. Every id and channel here is made up."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest

from sizeup.app import make_app
from sizeup.cloud.stations import META_BEFORE, META_UNTIL, SILENT_MAX_S
from sizeup.radio.fm import RATE, Channel, Segment
from tests.test_app import PAGE_TEXT, FakeWhisper, tone, voice, wait
from tests.test_cloud import HubRun, bare, call, enrol, hub_cfg, station_cfg, token_for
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


def swap(h, old="t", ago=0.0, silent=0.0) -> float:
    """The old station revoked `ago` s ago, last heard `silent` s before that, and deleted: when it was revoked."""
    reg, at = h.app.hub.stations, time.time() - ago
    h.app.hub._take(old).last_seen = at - silent
    clock, reg.clock = reg.clock, lambda: at
    reg.revoke(old)
    reg.clock = clock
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


@pytest.mark.parametrize("silent, limit", [(0, 0), (180, 180), (3 * 3600, 600)])
def test_an_old_station_that_was_silent_counts_until_it_was_last_heard(hub, silent, limit):
    """What only the new one heard since is applied, and nothing from hours ago."""
    at = swap(hub, ago=60, silent=silent)
    assert hub.app.hub.stations.primary_since("st-b") == pytest.approx(at - limit)
    post_state(hub)
    post(hub, [ev(1, at - 7200), ev(2, at - limit - 90), ev(3, at - limit + 5), ev(4, at + 5)])
    assert hub.applied == [3, 4]


def test_connected_or_never_heard(hub):
    reg = hub.app.hub.stations
    assert reg._until("t", reg.row("t"), 5000.0) == 5000.0 - SILENT_MAX_S
    assert post_state(hub, token=T, sid="t") == 200
    now = time.time()
    assert reg._until("t", reg.row("t"), now) == now


@pytest.mark.parametrize("ago, limit", [(180, 180), (3 * 3600, 600)])
def test_a_hub_restart_after_it_went_silent(tmp_path, ago, limit):
    """Its token's last use is in hub.sqlite; and what the Revoke wrote down holds over a restart before the Delete."""
    h = run(tmp_path)
    assert post_state(h, token=T, sid="t") == 200
    h.app.hub.stations._w("UPDATE stations SET last_used = ? WHERE id = 't'", (time.time() - ago,))
    h.close()
    h = run(tmp_path)
    h.app.hub.stations.revoke("t")
    at = h.app.hub.stations.row("t")["revoked"]
    h.close()
    h = run(tmp_path)
    h.app.hub.stations.delete("t")
    assert h.app.hub.stations.primary_since("st-b") == pytest.approx(at - limit, abs=30)
    h.close()


def test_revoked_by_an_older_build(hub):
    reg = hub.app.hub.stations
    reg.revoke("t")
    at = reg.row("t")["revoked"]
    reg.forget_meta(META_UNTIL)
    reg.delete("t")
    assert reg.primary_since("st-b") == at - SILENT_MAX_S


def test_a_page_only_the_new_one_heard_makes_its_card(tmp_path):
    """The old one dead for three minutes: a real station, its outbox, and the hub's own matching."""
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    app = make_app(station_cfg(tmp_path, h.url, station_id="st-b", cloud_token=B))
    app.stt.client = FakeWhisper({6: PAGE_TEXT})
    app.stt.start()

    def queued(cad):
        return [i for i in cad.state()["incidents"] if i["status"] == "queued"]
    try:
        now = time.time()
        app.link.outbox.add("page", {"id": "old", "label": "South 2", "start": now - 7200, "end": now - 7190, "raw": PAGE_TEXT,
                                     "status": "done"}, None, at=now - 7190)
        audio = np.concatenate([tone(349.1, 1.0), tone(311.1, 3.0), np.zeros(int(0.2 * RATE)), voice(6.0)]).astype(np.float32)
        app._segment(Channel(470.2, "South 2"), Segment(now, now + len(audio) / RATE, audio, 25.0))
        assert wait(lambda: queued(app.cad), 60)
        swap(h, silent=180)
        app.link.start()
        assert wait(lambda: app.link.outbox.pending()[0] == 0, 90)
        assert wait(lambda: queued(h.app.cad), 30)
        (card,) = queued(h.app.cad)
        assert card["address"] == queued(app.cad)[0]["address"] and h.app.hub.station("st-b").old == 1
        assert abs(card["created_at"] - now) < 120
    finally:
        app.stop()
        h.close()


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
