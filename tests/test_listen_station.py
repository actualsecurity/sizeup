"""A second station let in to listen (#1071 H3b, sizeup/cloud/listen.py): its posts are taken and nothing it hears changes
anything. The events are the contracts' recorded ones, at times of now; every id, build and channel here is made up."""

from __future__ import annotations

import base64
import copy
import json
import sqlite3
import threading
import time

import pytest

from sizeup import notify
from sizeup.cloud import health, liveaudio
from sizeup.cloud.hub import CURSOR_OF, StationOffline
from sizeup.cloud.listen import AHEAD_S, POOL_OFF, Lane, began
from sizeup.cloud.stations import META_LISTEN, StationError
from sizeup.cloud.sttinput import CAP as STT_CAP
from tests import contracts as c
from tests.test_cloud import HubRun, bare, call, enrol, hub_cfg, station_cfg, token_for
from tests.test_station_state import in_flight
from tests.test_station_view import status

STATE, EVENTS = "/api/station/state", "/api/station/events"
B, T = token_for("st-b"), token_for("t")
WAV = b"RIFF" + b"\0" * 60


def run(tmp_path) -> HubRun:
    h = HubRun(hub_cfg(tmp_path))
    enrol(h.app.hub.stations, B, primary=False)
    h.dir = tmp_path / "hub"
    return h


def swap(h, tmp_path) -> HubRun:
    """The next task: a takeover."""
    h.close()
    return run(tmp_path)


@pytest.fixture()
def hub(tmp_path):
    h = run(tmp_path)
    yield h
    h.close()


class Copies:
    """What compares the copies (another module's), here a list."""

    def __init__(self):
        self.got = []

    def note(self, station, primary, kind, data, audio, skew, now):
        self.got.append((station, primary, kind, data.get("id"), audio, skew))

    def ids(self, h) -> list:
        assert h.app.hub.listen.lane.idle(10)
        return [(g[0], g[3]) for g in self.got]


def copies(h) -> Copies:
    h.app.hub.copies = out = Copies()
    return out


def let_in(h, sid: str = "st-b", ago: float = 0.0) -> float:
    reg = h.app.hub.stations
    assert reg.act({"action": "listen", "id": sid}, "Casey")["ok"]
    if ago:
        reg._listen(sid, {"at": time.time() - ago, "by": "Casey"})
    return reg.listening()[sid]["at"]


def post_state(h, token=B, sid="st-b", at=None, **kw):
    return call(h.url + STATE, "POST", {"at": time.time() if at is None else at, "status": status(id=sid, **kw),
                                        "talking": [], "paging": []}, token=token)


def tx(seq: int, start: float, kind: str = "traffic", audio: bytes | None = None) -> dict:
    return {"seq": seq, "at": start + 3, "type": kind, "audio": base64.b64encode(audio).decode() if audio else None,
            "audio_dropped": False, "data": {"id": f"FG1-{int(start * 1000)}", "source": "FG1", "start": start,
                                             "end": start + 3, "text": "made up words", "status": "done"}}


def post(h, evs, token=B, epoch="e1"):
    code, out = call(h.url + EVENTS, "POST", {"epoch": epoch, "events": evs}, token=token)
    return code, bare(out)


def recorded_events() -> list[dict]:
    """Every event the contracts have a recording of, a few seconds old."""
    now, out = time.time(), []
    for _name, doc in c.vectors("station-events", "valid"):
        for ev in (doc.get("events") or []) if isinstance(doc, dict) else []:
            ev = copy.deepcopy(ev)
            if "start" in ev["data"]:
                ev["data"].update(start=now - 5, end=now - 2)
            out.append(dict(ev, seq=len(out) + 1, at=now - 1))
    assert {e["type"] for e in out} >= {"page", "page_text", "traffic", "retext", "alarm", "source_event", "source_health"}
    return out


KEPT = ("station_epoch", "station_seq", CURSOR_OF, "station_clock", "station_proc:t")     # the primary's own


def tables(h) -> dict:
    """Every row of the hub's databases, but what is kept per station."""
    out = {}
    for f in ("cad.sqlite", "hub.sqlite", "audio.sqlite"):
        db = sqlite3.connect(h.dir / f)
        try:
            for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
                rows = db.execute(f'SELECT * FROM "{t}"').fetchall()
                if (f, t) == ("hub.sqlite", "meta"):
                    rows = [r for r in rows if not r[0].startswith("station_") or r[0] in KEPT]
                if (f, t) != ("hub.sqlite", "stations"):
                    out[f"{f}:{t}"] = sorted(map(repr, rows))
        finally:
            db.close()
    return out


# -- one station -------------------------------------------------------------------------------------------------------

def test_with_none_let_in_nothing_changes(hub):
    h, cp = hub.app.hub, copies(hub)
    code, out = post_state(hub, token=T, sid="t")
    assert code == 200 and "role" not in out and {STT_CAP, "stt_pool", "live_audio"} <= set(out["caps"])
    assert post(hub, [tx(1, time.time())], token=T) == (200, {"ok": True, "acked": 1, "applied": 1})
    assert cp.ids(hub) == [] and h.listening() == [] and hub.app.mdb.get(META_LISTEN, "") == ""
    assert post(hub, [tx(1, time.time())])[0] == 409 and "listening" not in h.station_live("t")


def test_one_that_listens_takes_none_of_the_pools_clips(hub):
    h = hub.app.hub
    assert h.station_of(B) == "st-b"                         # (as ever: the pool's own opt-in decides)
    let_in(hub)
    assert h.station_of(B) is None and h.station_of(T) == "t"


# -- the admin's act ---------------------------------------------------------------------------------------------------

def test_listen_and_stop_are_an_admins_act(hub):
    reg, notes = hub.app.hub.stations, []
    for act, sid, why in (("listen", "t", "is the hub's station"), ("listen", "st-none", "no station"),
                          ("stop", "st-b", "doesn't listen")):
        with pytest.raises(StationError, match=why):
            reg.act({"action": act, "id": sid})
    post_state(hub)
    assert reg.refusals() and reg.others()
    reg.act({"action": "listen", "id": "st-b"}, "Casey", lambda *a: notes.append(a))
    assert not reg.refusals() and not reg.others() and reg.listening()["st-b"]["by"] == "Casey"
    with pytest.raises(StationError, match="listens already"):
        reg.act({"action": "listen", "id": "st-b"})
    assert post_state(hub)[0] == 200
    row = hub.app.hub.station_live("st-b")
    assert row["state"] == "online" and row["listening"]["by"] == "Casey" and "primary" not in row
    reg.act({"action": "stop", "id": "st-b"}, "Casey", lambda *a: notes.append(a))
    assert notes == [("stations/st-b", "refused", "listening"), ("stations/st-b", "listening", "refused")]
    code, out = post_state(hub)
    assert code == 409 and out["reason"] == "multi_station_off"
    assert hub.app.hub.station_live("st-b")["state"] == "refused"


def test_a_revoke_ends_it(hub):
    reg = hub.app.hub.stations
    let_in(hub)
    reg.revoke("st-b")
    assert reg.listening() == {} and hub.app.mdb.get(META_LISTEN, "") == ""
    with pytest.raises(StationError, match="revoked"):
        reg.listen("st-b")


def test_the_one_that_becomes_the_hubs_station_listens_no_more(hub):
    h, now = hub.app.hub, time.time()
    let_in(hub)
    assert post(hub, [tx(1, now)])[1]["applied"] == 0
    h.stations.revoke("t")
    h.stations.delete("t")
    post_state(hub)
    assert post(hub, [tx(1, now), tx(2, now + 30)])[1] == {"ok": True, "acked": 2, "applied": 1}      # its cursor goes on
    assert h.is_primary(h.station("st-b")) and h.listening() == [] and hub.app.mdb.get(META_LISTEN, "") == ""


# -- nothing it hears changes anything ---------------------------------------------------------------------------------

def test_its_events_are_acked_and_nothing_changes(hub, monkeypatch):
    h = hub.app.hub
    post_state(hub, token=T, sid="t")
    post(hub, [tx(1, time.time())], token=T)
    let_in(hub, ago=60)
    assert post_state(hub)[0] == 200
    pushed, applied = [], []
    for cls in (notify.Notifier, notify.KindNotifier):
        monkeypatch.setattr(cls, "send", lambda self, *a, **kw: pushed.append(a) or True)
    real = hub.app.apply
    hub.app.apply = lambda kind, *a: (applied.append(kind), real(kind, *a))
    cp, evs, was, jobs = copies(hub), recorded_events(), tables(hub), h.jobs.pending()
    code, out = call(hub.url + EVENTS, "POST", {"epoch": "e1", "events": evs}, token=B)
    assert code == 200 and bare(out) == {"ok": True, "acked": len(evs), "applied": 0}
    assert c.errors("station-events-answer", out) == [] and out["live_want"]["channels"] == []
    compared = [e["data"]["id"] for e in evs if e["type"] in ("traffic", "page", "page_text")]
    assert set(compared) <= {i for _s, i in cp.ids(hub)} and {s for s, _i in cp.ids(hub)} == {"st-b"}
    assert applied == [] and pushed == [] and tables(hub) == was
    assert h.jobs.pending() == jobs and not h.station("st-b").jobs.pending() and h.errors == 0
    n = h.station_live("st-b")["listening"]["events"]
    assert sum(n.values()) == len(evs) and n["page"] == sum(e["type"] == "page" for e in evs)
    post(hub, [dict(e, seq=e["seq"] + 1) for e in evs], token=T)               # (the same from the hub's own station)
    assert set(applied) == {e["type"] for e in evs} and tables(hub) != was


def test_its_talkers_and_state_are_its_own(hub, monkeypatch):
    h = hub.app.hub
    h.build = "a" * 40
    post_state(hub, token=T, sid="t")
    was = h.status, h.last_seen, h.last_state, h.skew
    let_in(hub)
    monkeypatch.setattr(h.relay.want, "channels", lambda: {"fm:FG1"})          # (someone listens to a channel)
    assert h.relay.want.signal()["channels"] == ["fm:FG1"]
    ran = []
    monkeypatch.setattr(h.health_, "observe", lambda st: ran.append("health"))
    for name in ("channels_check", "alert_keys_check", "stt_terms_check", "station_restarted", "station_posted",
                 "reception_seen"):
        monkeypatch.setattr(hub.app, name, lambda *a, _n=name, **kw: ran.append(_n))
    code, out = call(hub.url + STATE, "POST", {
        "at": time.time() - 100, "boot_id": "b1", "proc": "p1", "wall_steps": 0, "status": status(id="st-b"), "paging": [],
        "talking": [{"key": "k", "channel": "FG1", "radio_id": "1", "talk_since": time.time()}]}, token=B)
    assert code == 200 and out["role"] == "listening" and out["build"] == "a" * 40 and out["station"] == "st-b"
    assert out["caps"] == ["p25_systems", "traffic_pending"] and out["pool"] == POOL_OFF
    assert out["live_want"]["channels"] == [] and out["live_want"]["rev"] == h.relay.want.signal()["rev"]
    assert c.errors("station-state-answer", out) == [] and ran == []
    me = h.station("st-b")
    assert h.listening() == [me] and h.taken() == [h._primary] and h._primary is not me
    assert 99 < me.skew < 102 and me.status["id"] == "st-b" and me.turn()["connected"] and me.proc == "p1"
    assert len(me.live.state()) == 1 and hub.app.live.state() == []
    assert (h.status, h.last_seen, h.last_state, h.skew) == was


def test_it_updates_when_it_is_ready_and_nobody_waits_for_it(hub):
    let_in(hub)
    ready = {"build": "a" * 40, "update": {"state": "deferred", "to": "b" * 40, "hold": {"phase": "turn", "why": "", "since": 5.0}}}
    assert post_state(hub, version=ready)[1]["turn"] == {"on": False}
    assert post_state(hub, token=T, sid="t", version=ready)[1]["turn"] == {"on": False}
    assert not hub.app.mdb.get("update_turns", "")


def test_its_other_posts_are_dropped_for_good(hub):
    h = hub.app.hub
    let_in(hub)
    was, put = tables(hub), []
    hub.app.put_stt_input = lambda *a, **kw: put.append(a)
    for layer in (hub.app.aircraft, hub.app.vessels):
        if layer is not None:
            layer.station_ingest = lambda *a: put.append(a)
    assert call(hub.url + "/api/station/stt", "POST", {"v": 1, "items": [{"n": 7, "id": "FG1-1"}, {"n": 8}, {"n": True}, "x"]},
                token=B) == (200, {"ok": True, "stored": [], "refused": [7, 8]})
    for what in ("aircraft", "vessels"):
        code, out = call(hub.url + f"/api/station/{what}", "POST", {"v": 1, "at": time.time(), what: []}, token=B)
        assert code == 200 and out["ok"] and out["every"] >= 10
    code, out = call(hub.url + "/api/station/live", "POST", {"v": 1, "station": "st-b", "streams": [
        {"sid": "s1", "kind": "fm", "key": "fm:FG1", "channel": "FG1", "start": time.time(), "chunks": []}]}, token=B)
    assert code == 200 and out["stop"] == ["s1"] and out["live_want"]["channels"] == []
    assert c.errors("station-live-answer", out) == [] and h.relay.streams == {} and put == [] and tables(hub) == was
    assert call(hub.url + "/api/station/jobs?wait=0", token=B) == (200, {"jobs": []})
    with pytest.raises(StationOffline):
        h.call("x", {}, 0.1, station="st-b")


def test_another_id_in_its_status_is_refused(hub):
    let_in(hub)
    code, out = post_state(hub, sid="st-c")
    assert code == 401 and out["reason"] == "id_mismatch"


# -- the comparison ----------------------------------------------------------------------------------------------------

def test_the_primarys_copies_go_along_while_one_listens(hub):
    cp, now = copies(hub), time.time()
    post(hub, [tx(1, now)], token=T)
    let_in(hub, ago=60)
    post_state(hub)
    mine, its = tx(2, now + 1, audio=WAV), tx(1, now + 1.2, audio=WAV)
    post(hub, [mine], token=T)
    post(hub, [its])
    assert cp.ids(hub) == [("t", mine["data"]["id"]), ("st-b", its["data"]["id"])]
    assert [g[1] for g in cp.got] == [True, False] and all(g[4] == WAV for g in cp.got)


def test_a_comparison_that_hangs_and_fails_is_in_nobodys_way(hub):
    go = threading.Event()

    class Bad:
        def note(self, **kw):
            go.wait(60)
            raise RuntimeError("no")
    hub.app.hub.copies = Bad()
    let_in(hub, ago=60)
    try:
        for n in (1, 2):                                     # (call() gives up after 10 s)
            assert post(hub, [tx(n, time.time())], token=T) == (200, {"ok": True, "acked": n, "applied": 1})
    finally:
        go.set()
    lane = hub.app.hub.listen.lane
    assert lane.idle(10) and lane.failed == 2 and hub.app.hub.errors == 0


def test_what_waits_to_be_compared_is_bounded():
    go, said = threading.Event(), []
    lane = Lane(said.append)
    for _ in range(600):
        lane.put(lambda **kw: go.wait(60), {"audio": None})
    assert lane.dropped == 100 and said == ["hub: copies: behind, an event left out"]
    go.set()
    assert lane.idle(10)
    lane.put(lambda **kw: None, {"audio": b"x" * (17 * 1024 * 1024)})
    assert lane.dropped == 101
    lane.put(lambda **kw: None, {"audio": None, "data": {"text": "x" * (17 * 1024 * 1024)}})      # (its data counts too)
    assert lane.dropped == 102


# -- its old outbox ----------------------------------------------------------------------------------------------------

def test_when_an_event_began():
    now = 1_800_000_000.0
    assert began({"at": now, "data": {"id": "FG1-1799999990000"}}, 5.0, now) == now - 5
    assert began({"at": now, "data": {"id": "4101-1799999980_476075000.0-call_1"}}, 0.0, now) == now - 20
    assert began({"at": now, "data": {"start": now - 30}}, 0.0, now) == now - 30
    assert began({"at": now - 7, "data": {}}, 0.0, now) == now - 7
    for ev, skew in (({"data": {}}, 0.0), ({"at": now, "data": {}}, None), ({"at": now + AHEAD_S + 1, "data": {}}, 0.0),
                     ({"at": True, "data": None}, 0.0)):
        assert began(ev, skew, now) is None


@pytest.mark.parametrize("clock", [0.0, 7200.0, -7200.0])
def test_what_it_kept_from_before_is_never_used(tmp_path, clock):
    """clock: how far its own is ahead. A takeover while the old outbox drains."""
    h = run(tmp_path)
    post_state(h, at=time.time() + clock)
    assert post(h, [tx(1, time.time())])[0] == 409
    at = let_in(h, ago=100)
    since = at + clock                                       # ... on its clock
    refill = dict(tx(5, since - 30, kind="retext"), at=since + 9)      # of a clip from before, queued after
    del refill["data"]["start"]
    evs = [tx(1, since - 5000), tx(2, since - 50, kind="page"), tx(3, since - 40, kind="alarm"), tx(4, since - 2), refill,
           tx(6, since + 5), dict(tx(7, since), data={"n": 1}, at=None), tx(8, since + 10)]
    cp = copies(h)
    assert post(h, evs[:3])[1]["acked"] == 3 and cp.ids(h) == []
    h = swap(h, tmp_path)
    cp = copies(h)
    assert h.app.hub.stations.listening()["st-b"]["at"] == at
    assert post(h, evs[:4])[1]["acked"] == 4                 # before its first state post here: its clock isn't known
    post_state(h, at=time.time() + clock)
    assert post(h, evs)[1] == {"ok": True, "acked": 8, "applied": 0}
    assert cp.ids(h) == [("st-b", evs[5]["data"]["id"]), ("st-b", evs[7]["data"]["id"])]
    assert h.app.hub.station_live("st-b")["listening"]["old"] == 3      # (4, 5 and 7)
    h.close()


def test_after_a_takeover_what_comes_before_its_clock_is_known_is_dropped(tmp_path):
    h = run(tmp_path)
    let_in(h, ago=100)
    h = swap(h, tmp_path)
    cp = copies(h)
    post(h, [tx(1, time.time() - 5)])
    post_state(h)
    later = tx(2, time.time())
    post(h, [later])
    assert cp.ids(h) == [("st-b", later["data"]["id"])]
    h.close()


def test_stopped_and_let_in_again_starts_anew(hub):
    reg, cp, now = hub.app.hub.stations, copies(hub), time.time()
    let_in(hub, ago=60)
    post_state(hub)
    first, meanwhile = tx(1, now - 30), tx(2, now - 5)
    post(hub, [first])
    reg.stop("st-b")
    assert post(hub, [meanwhile])[0] == 409
    let_in(hub)
    last = tx(3, time.time() + 0.01)
    post(hub, [meanwhile, last])
    assert [i for _s, i in cp.ids(hub)] == [first["data"]["id"], last["data"]["id"]]
    assert hub.app.hub.station_live("st-b")["listening"]["events"] == {"traffic": 2}


# -- its cursor --------------------------------------------------------------------------------------------------------

def test_its_cursor_is_its_own(tmp_path):
    h = run(tmp_path)

    def older() -> list:
        return [h.app.mdb.get(k) for k in ("station_epoch", "station_seq", CURSOR_OF)]
    post(h, [tx(n, time.time() + n) for n in (1, 2, 3)], token=T)
    let_in(h)
    assert post(h, [tx(1, time.time())], epoch="e9")[1]["acked"] == 1
    assert older() == ["e1", "3", "t"] and json.loads(h.app.mdb.get("station_cursor:st-b")) == ["e9", 1]
    h = swap(h, tmp_path)
    post(h, [tx(1, time.time()), tx(2, time.time())], epoch="e9")
    assert h.app.hub.station("st-b").seq == 2 and h.app.hub.station_live("st-b")["listening"]["events"] == {"traffic": 1}
    assert older() == ["e1", "3", "t"]
    h.close()


def test_the_former_primary_added_again_to_listen(hub):
    """The hub's station now hasn't posted yet, and the older builds' keys still say the former one's cursor."""
    h, now = hub.app.hub, time.time()
    post(hub, [tx(1, now)], token=T)
    h.stations.revoke("t")
    h.stations.delete("t")
    assert h.stations.record_primary() == "st-b"
    enrol(h.stations, T, primary=False)
    let_in(hub, "t")
    assert post(hub, [tx(1, now), tx(2, now + 1)], token=T)[1] == {"ok": True, "acked": 2, "applied": 0}
    assert h._primary.id == "st-b" and [m.id for m in h.listening()] == ["t"]
    assert hub.app.mdb.get(CURSOR_OF) == "st-b" and json.loads(hub.app.mdb.get("station_cursor:t")) == ["e1", 2]
    post_state(hub)
    assert post(hub, [tx(1, now + 30)])[1] == {"ok": True, "acked": 1, "applied": 1}


def delete(h, sid: str) -> None:
    h.stations.revoke(sid)
    h.stations.delete(sid)


@pytest.mark.parametrize("between", [lambda h: delete(h, "t"), lambda h: h.app.mdb.put("station_legacy_id", "st-b")])
def test_a_batch_under_way_while_it_becomes_the_primary_is_applied(hub, between):
    """Only the registry changes meanwhile; nobody has posted to the hub since."""
    h = hub.app.hub
    let_in(hub)
    post_state(hub)
    body = {"epoch": "e1", "events": [tx(1, time.time() + 30)]}            # (heard after the Revoke)
    code, out = in_flight(hub, "st-b", EVENTS, body, lambda: between(h))
    assert code == 200 and bare(out) == {"ok": True, "acked": 1, "applied": 1}
    assert h.is_primary(h.station("st-b")) and h.stations.record_primary() == "st-b"
    assert not h.stations.refusals() and not h.stations.others()


@pytest.mark.parametrize("what", ["state", "aircraft", "vessels", "stt", "live"])
def test_its_other_posts_under_way_while_it_becomes_the_primary(hub, what):
    let_in(hub)
    body = {"v": 1, "at": time.time(), "aircraft": [], "vessels": [], "items": [], "streams": [], "status": status(id="st-b")}
    body = {k: body[k] for k in ("at", "status")} if what == "state" else body
    code, out = in_flight(hub, "st-b", f"/api/station/{what}", body, lambda: delete(hub.app.hub, "t"))
    assert code == 200 and "role" not in out and not hub.app.hub.stations.refusals()
    if what == "state":
        assert STT_CAP in out["caps"]


def test_after_the_primarys_revoke_it_holds_what_it_hears(hub):
    """Until the Delete the record still names the old one: what this one hears then is the only copy."""
    h, now = hub.app.hub, time.time()
    let_in(hub, ago=60)
    assert post_state(hub)[0] == 200 and post(hub, [tx(1, now - 9)])[1]["applied"] == 0
    h.stations.revoke("t")
    heard = tx(2, time.time() + 30)
    code, out = post(hub, [heard])
    assert code == 409 and out["reason"] == "multi_station_off" and h.station("st-b").seq == 1
    assert post_state(hub)[1]["role"] == "listening"
    h.stations.delete("t")
    assert post(hub, [heard]) == (200, {"ok": True, "acked": 2, "applied": 1})


def test_a_revoke_while_its_batch_is_under_way(hub):
    let_in(hub, ago=60)
    body = {"epoch": "e1", "events": [tx(1, time.time())]}
    assert in_flight(hub, "st-b", EVENTS, body, lambda: hub.app.hub.stations.revoke("t"))[0] == 409
    assert hub.app.hub.station("st-b").seq == 0


def test_the_primary_on_a_new_token_after_a_revoke_it_listens_on(hub):
    let_in(hub, ago=60)
    hub.app.hub.stations.revoke("t")
    assert post(hub, [tx(1, time.time())])[0] == 409
    hub.app.hub.stations.rotate("t")
    assert post(hub, [tx(1, time.time())])[1]["applied"] == 0


@pytest.mark.parametrize("path", [EVENTS, STATE])
def test_a_post_under_way_while_it_is_deleted(hub, path):
    h, cp = hub.app.hub, copies(hub)
    post_state(hub, token=T, sid="t")
    let_in(hub)
    post_state(hub)

    def between():
        h.stations.revoke("st-b")
        h.stations.delete("st-b")
    body = {"epoch": "e1", "events": [tx(1, time.time())]} if path == EVENTS else \
        {"at": time.time(), "status": status(id="st-b")}
    code, out = in_flight(hub, "st-b", path, body, between)
    assert code == 401 and out["reason"] == "token_revoked" and cp.ids(hub) == []
    assert h.station("st-b") is None and [m.id for m in h.station_states()] == ["t"] and h.listening() == []
    assert not h.stations.others() and not h.stations.refusals()
    left = {k for (k,) in hub.app.mdb.db.execute("SELECT key FROM meta WHERE key LIKE '%st-b%' OR key = ?", (META_LISTEN,))}
    assert left <= {"station_cursor:st-b", "station_proc:st-b"} and h.listen._seen == {}


# -- its incident adapter ----------------------------------------------------------------------------------------------

def test_its_adapter_raises_an_alert_and_nothing_is_applied(hub):
    h, now, key = hub.app.hub, time.time(), "adapter_twice:st-b"

    def alerts(at: float) -> dict:
        return h.health_.conditions(h.health_.model(), at)[0]
    let_in(hub, ago=100)
    post_state(hub)
    src = next(e for e in recorded_events() if e["type"] == "source_health")
    post(hub, [dict(src, seq=1, at=now - 200)])
    assert key not in alerts(now)                            # (from before it was let in)
    was = tables(hub)
    post(hub, [dict(src, seq=2, at=now - 1)])
    a = alerts(now)[key]
    assert a["severity"] == "critical" and "st-b" in a["title"] and tables(hub) == was
    assert health.hub_own(key) and health.alert_kind(key) in health.MUTE_KINDS
    assert key not in alerts(now + 400)
    h.stations.stop("st-b")
    assert key not in alerts(now)


# -- a real station ----------------------------------------------------------------------------------------------------

def test_a_real_station_is_refused_let_in_and_drains(tmp_path):
    """StationLink and its outbox against the hub over HTTP: refused it holds everything; let in it sends all of it, the
    old part is dropped, and it goes on without an error."""
    from sizeup.app import make_app
    h = run(tmp_path)
    cp = copies(h)
    said: list[str] = []
    app = make_app(station_cfg(tmp_path, h.url, station_id="st-b", cloud_token=B))
    link = app.link
    link.log = said.append
    link._set_caps([STT_CAP, "stt_pool", liveaudio.CAP, "traffic_pending"])       # (kept from when it was the hub's own)
    now = time.time()
    for n in range(30):
        link.outbox.add("traffic", tx(0, now - 90000 + n)["data"], WAV, at=now - 89997 + n)
    link.outbox.add("page", {"id": f"South2-{int((now - 80000) * 1000)}", "start": now - 80000}, WAV, at=now - 80000)

    def until(done, s=60):
        end = time.time() + s
        while not done():
            assert time.time() < end, said[-5:]
            time.sleep(0.05)
    try:
        link.start()
        until(lambda: any("multi_station_off" in m for m in said))
        assert link.outbox.pending()[0] == 31
        let_in(h)
        until(lambda: link.outbox.pending()[0] == 0 and link.connected(), 90)
        until(lambda: link.hub_caps == frozenset({"traffic_pending", "p25_systems"}))
        until(lambda: h.app.hub.station("st-b").skew_known)
        until(lambda: h.app.hub.station("st-b").polling > 0)       # (each of its threads has had its answer now)
        mark = len(said)
        assert cp.ids(h) == [] and not link.pool_takes() and not link.live_want.any()
        fresh = tx(0, time.time())["data"]
        link.outbox.add("traffic", fresh, WAV)
        link._wake.set()
        until(lambda: link.outbox.pending()[0] == 0)
        until(lambda: cp.ids(h) == [("st-b", fresh["id"])])
        assert not link.outbox.summary()["n"] and link.last_error == "" and not link.restarts
        bad = ("error", "refused", "http", "failed")               # (another line may still land: its "connected to", say)
        assert not [m for m in said[mark:] if any(w in m.lower() for w in bad)], said
        assert not any("CRITICAL" in m or "raised" in m for m in said), said
        assert h.app.hub.station_live("st-b")["listening"]["old"] == 31
    finally:
        app.stop()
        h.close()
