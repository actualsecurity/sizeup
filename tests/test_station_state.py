"""Each station's state apart (#1071 H1, sizeup/cloud/stationstate.py): the outbox cursor per station with its move from
the one-station keys and back, a takeover and a rollback, jobs for one station only, a refused station that changes nothing
but its row, and turn(): the coverage alerts' own decision, an update kept over a takeover, and null for what isn't known.
Every id, build and channel here is made up."""

from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sizeup import fence
from sizeup.cloud import health
from sizeup.cloud.hub import CURSOR_OF, StationOffline
from sizeup.cloud.station import StationLink
from sizeup.cloud.stationmode import station_hold
from tests.test_cloud import HubRun, call, enrol, hub_cfg, station_cfg, token_for
from tests.test_station_rename import old_rename
from tests.test_station_view import status

STATE, EVENTS = "/api/station/state", "/api/station/events"
B = token_for("st-b")


@pytest.fixture()
def hub(tmp_path):
    h = run(tmp_path)
    yield h
    h.close()


def run(tmp_path) -> HubRun:
    """A hub on tmp_path's files, with what it applies recorded instead."""
    h = HubRun(hub_cfg(tmp_path))
    h.applied = []
    h.app.apply = lambda kind, data, audio=None: h.applied.append(data["n"])
    return h


def again(h: HubRun, tmp_path) -> HubRun:
    """The next task after h stopped: a deploy or a takeover."""
    h.close()
    return run(tmp_path)


def events(h, seqs, epoch="e1", **kw):
    return call(h.url + EVENTS, "POST", {"epoch": epoch, "events": [{"seq": n, "type": "x", "data": {"n": n}}
                                                                    for n in seqs]}, **kw)


def meta(h, key: str) -> str:
    return h.app.mdb.get(key, "")


def move(h, old: str, new: str) -> None:
    """The hub's station deleted, and another in its place."""
    reg = h.app.hub.stations
    reg.revoke(old)
    reg.delete(old)
    enrol(reg, token_for(new))


# -- the cursor --------------------------------------------------------------------------------------------------------

def test_the_cursor_moves_over_from_the_one_station_keys(tmp_path):
    h = run(tmp_path)
    h.app.mdb.put("station_epoch", "e1")                     # hub.sqlite as the build before this left it
    h.app.mdb.put("station_seq", "7")
    h = again(h, tmp_path)
    assert (h.app.hub.epoch, h.app.hub.seq) == ("e1", 7)
    code, out = events(h, [6, 7, 8])
    assert code == 200 and out["acked"] == 8 and h.applied == [8]
    assert (meta(h, "station_epoch"), meta(h, "station_seq")) == ("e1", "8")
    assert json.loads(meta(h, "station_cursor:t")) == ["e1", 8] and meta(h, CURSOR_OF) == "t"
    h.close()


def test_a_takeover_between_two_batches(tmp_path):
    h = run(tmp_path)
    events(h, [1, 2])
    h = again(h, tmp_path)
    assert events(h, [2, 3])[1]["acked"] == 3 and h.applied == [3]
    h.close()


def test_a_rollback_goes_on_from_the_same_event_and_so_does_the_way_back(tmp_path):
    h = run(tmp_path)
    events(h, [1, 2, 3])
    assert (meta(h, "station_epoch"), meta(h, "station_seq")) == ("e1", "3")      # what the older build starts from
    h.app.mdb.put("station_seq", "9")                        # ... it applied 4 to 9, and knows no other key
    h = again(h, tmp_path)
    assert events(h, [3, 9, 10])[1]["acked"] == 10 and h.applied == [10]
    h.app.mdb.put("station_epoch", "e2")                     # back once more: the station has a new outbox since
    h.app.mdb.put("station_seq", "2")
    h = again(h, tmp_path)
    assert events(h, [2, 3], epoch="e2")[1]["acked"] == 3 and h.applied == [3]
    h.close()


def test_the_cursor_is_written_whole_or_not_at_all(hub):
    events(hub, [1])
    me = hub.app.hub.station("t")
    me.epoch, me.seq = "e2", 5
    allowed = fence.GuardedConnection._gate
    try:
        fence.GuardedConnection._gate = lambda self, sql: (_ for _ in ()).throw(fence.FencedWrite("not the leader"))
        with pytest.raises(fence.FencedWrite):
            hub.app.hub._save_cursor(me)
    finally:
        fence.GuardedConnection._gate = allowed
    assert [meta(hub, k) for k in ("station_epoch", "station_seq", "station_cursor:t")] == ["e1", "1", '["e1", 1]']


@pytest.mark.parametrize("restart", [False, True])
def test_a_rename_keeps_the_cursor(tmp_path, restart):
    h = run(tmp_path)
    events(h, [1, 2])
    old_rename(h.app.hub.stations, "t", "st-b")
    h.app.hub.stations._w("DELETE FROM stations WHERE id = 't'", ())
    enrol(h.app.hub.stations, B)
    if restart:
        h = again(h, tmp_path)
    n = len(h.applied)
    assert events(h, [2, 3], token=B)[1]["acked"] == 3 and h.applied[n:] == [3]
    assert h.app.hub.station("t") is None and h.app.hub.station("st-b").seq == 3
    assert json.loads(meta(h, "station_cursor:st-b")) == ["e1", 3]
    h.close()


@pytest.mark.parametrize("restart", [False, True])
def test_another_station_as_the_primary_starts_from_its_own_cursor(tmp_path, restart):
    """Also when both outboxes had the same epoch: nothing of the new one is skipped as the old one's."""
    h = run(tmp_path)
    events(h, [1, 2, 3])
    was = h.app.hub.station("t")
    move(h, "t", "st-b")
    assert h.app.hub.station("t") is None
    if restart:
        h = again(h, tmp_path)
    n = len(h.applied)
    assert events(h, [1, 2], token=B)[1]["acked"] == 2 and h.applied[n:] == [1, 2]
    me = h.app.hub.station("st-b")
    assert me is not was and h.app.hub.seq == me.seq == 2 and h.app.live is h.app.hub.live is me.live
    move(h, "st-b", "t")                                    # ... and back, with the outbox it had: none twice
    n = len(h.applied)
    assert events(h, [1, 2, 3, 4], token=token_for("t"))[1]["acked"] == 4 and h.applied[n:] == [4]
    h.close()


def test_let_in_as_the_primary_and_replaced_before_its_first_post_since_a_restart(tmp_path):
    h = run(tmp_path)
    enrol(h.app.hub.stations, B, primary=False)
    primary(h, "st-b")
    events(h, [1, 2, 3], token=B)
    primary(h, "t")
    events(h, [1], token=token_for("t"))
    h = again(h, tmp_path)
    me = h.app.hub._take("st-b")                             # (t is the primary again: two changes within one request)
    assert (me.epoch, me.seq) == ("e1", 3) and h.app.hub.is_primary(me) is False
    primary(h, "st-b")
    n = len(h.applied)
    assert events(h, [2, 3, 4], token=B)[1]["acked"] == 4 and h.applied[n:] == [4]
    h.close()


def in_flight(h, sid: str, path: str, post: dict, between) -> tuple[int, dict]:
    """A post that was let in, and between() done before its body is read."""
    def body(_max):
        between()
        return json.dumps(post).encode()
    code, raw, *_ = h.app.hub.handle("POST", path, "", {"Authorization": f"Bearer {token_for(sid)}"}, body)
    return code, json.loads(raw)


def batch(seqs, epoch="e1") -> dict:
    return {"epoch": epoch, "events": [{"seq": n, "type": "x", "data": {"n": n}} for n in seqs]}


def primary(h, sid: str) -> None:
    """The hub's station is another one now, and it posts."""
    h.app.mdb.put("station_legacy_id", sid)
    assert call(h.url + "/api/station/jobs?wait=0", token=token_for(sid))[0] == 200


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("epoch", ["e1", "e2"])
def test_a_batch_under_way_while_another_station_becomes_the_primary(tmp_path, restart, epoch):
    h = run(tmp_path)
    enrol(h.app.hub.stations, B, primary=False)
    events(h, [1, 2])
    new = [3, 4] if epoch == "e1" else [1, 2, 3]
    assert in_flight(h, "t", EVENTS, batch(new, epoch), lambda: primary(h, "st-b"))[1]["acked"] == new[-1]
    assert h.applied == [1, 2, *new] and h.app.hub.station("st-b").seq == 0
    if restart:
        h = again(h, tmp_path)
    primary(h, "t")
    n = len(h.applied)
    assert events(h, [*new, new[-1] + 1], epoch=epoch)[0] == 200 and h.applied[n:] == [new[-1] + 1]
    h.close()


def test_of_one_epoch_the_higher_seq_counts(hub):
    h = hub.app.hub
    hub.app.mdb.put_all({"station_epoch": "e1", "station_seq": "4", CURSOR_OF: "t", "station_cursor:t": '["e1", 6]'})
    assert h._load_cursor("t") == ("e1", 6)
    hub.app.mdb.put("station_seq", "9")                      # (a rollback's)
    assert h._load_cursor("t") == ("e1", 9)
    hub.app.mdb.put("station_epoch", "e2")
    assert h._load_cursor("t") == ("e2", 9)


@pytest.mark.parametrize("bad", ['["e1", Infinity]', '["e1"]', "7", "x", '["e1", null]'])
def test_a_cursor_row_that_cannot_be_read(hub, bad):
    hub.app.mdb.put("station_cursor:t", bad)
    assert hub.app.hub._cursor_row("t") is None


@pytest.mark.parametrize("other", [False, True])
def test_a_batch_under_way_while_its_station_is_deleted(hub, other):
    """Nothing delivered before is applied again, with another station in its place already or not."""
    h = hub.app.hub
    events(hub, [1, 2])

    def between():
        move(hub, "t", "st-b")
        if other:
            primary(hub, "st-b")
    assert in_flight(hub, "t", EVENTS, batch([1, 2, 3]), between)[1]["acked"] == 3 and hub.applied == [1, 2, 3]
    assert "t" not in [m.id for m in h.station_states()] and h.station("t") is None


@pytest.mark.parametrize("sid", ["t", "st-b"])
def test_a_state_post_under_way_does_not_bring_a_deleted_station_back(hub, sid):
    h = hub.app.hub
    enrol(h.stations, B, primary=False)
    events(hub, [1])

    def between():
        h.stations.revoke(sid)
        h.stations.delete(sid)
        primary(hub, "st-b" if sid == "t" else "t")
    in_flight(hub, sid, STATE, {"at": time.time(), "status": status(id=sid, version={"update": {"state": "current"}})}, between)
    assert h.station(sid) is None and sid not in [m.id for m in h.station_states()]
    assert not meta(hub, f"station_update:{sid}")


@pytest.mark.parametrize("known", [False, True])
def test_a_refused_station_that_becomes_the_primary_brings_its_talkgroups_shaped(hub, known):
    h = hub.app.hub
    if known:                                                # (the primary has posted to this process)
        events(hub, [1])
    enrol(h.stations, B, primary=False)
    rows = [{"tg": 101, "system": "metro", "tier": "main", "record": True}]
    call(hub.url + STATE, "POST", {"at": time.time(), "status": status(id="st-b", talkgroups=rows)}, token=B)
    primary(hub, "st-b")
    assert h.talkgroups[0]["tier_set"] is True and "transcribe" in h.talkgroups[0] and "alerts" in h.talkgroups[0]


# -- states and jobs ---------------------------------------------------------------------------------------------------

def test_two_states_do_not_mix_and_the_hubs_own_are_the_primarys(hub):
    h = hub.app.hub
    call(hub.url + STATE, "POST", {"at": time.time(), "status": status(id="t")})
    enrol(h.stations, B, primary=False)
    call(hub.url + STATE, "POST", {"at": time.time() - 50, "boot_id": "boot-b", "status": status(id="st-b")}, token=B)
    a, b = h.station("t"), h.station("st-b")
    assert h.station_states() == [a, b] and h.station("nobody") is None and h.station("") is None
    assert b.boot_id == "boot-b" and h.boot_id == a.boot_id == "" and b.skew > 40 > 5 > abs(h.skew)
    h.seq, h.epoch, h.errors = 12, "x", 3
    assert (a.seq, a.epoch, a.errors) == (12, "x", 3) and (b.seq, b.epoch, b.errors) == (0, "", 0)
    assert a.jobs is h.jobs is not b.jobs and a.live is h.live is not b.live and h.status is a.status


def test_a_job_goes_to_one_station_and_only_that_one_answers_it(hub):
    h = hub.app.hub
    enrol(h.stations, B, primary=False)
    call(hub.url + STATE, "POST", {"at": time.time(), "status": status(id="st-b")}, token=B)
    call(hub.url + "/api/station/jobs?wait=0")
    got = []
    t = threading.Thread(target=lambda: got.append(h.call("call", {"fn": "x"}, 10.0)))
    t.start()
    try:
        jobs = []
        while not jobs:
            assert call(hub.url + "/api/station/jobs?wait=0", token=B)[0] == 409
            jobs = call(hub.url + "/api/station/jobs?wait=0")[1]["jobs"]
        path = f"{hub.url}/api/station/jobs/{jobs[0]['id']}"
        assert call(path, "POST", {"ok": True, "result": "b"}, token=B)[0] == 409
        assert not h.station("st-b").jobs.finish(jobs[0]["id"], {"ok": True}) and not got     # (once it is taken too)
        assert call(path, "POST", {"ok": True, "result": "t"})[0] == 200
    finally:
        t.join(10)
    assert got[0]["result"] == "t"
    for sid in ("st-b", "nobody"):                          # refused, or no such station: never handed to another
        with pytest.raises(StationOffline):
            h.call("call", {"fn": "x"}, 5.0, station=sid)
    assert h.station("st-b").jobs.pending() == h.jobs.pending()


def test_the_channel_choices_go_to_each_station_the_hub_takes(hub, monkeypatch):
    h, sent = hub.app.hub, []
    enrol(h.stations, B, primary=False)
    st = status(id="st-b")
    st["channels"]["sig"] = "other choices"
    call(hub.url + STATE, "POST", {"at": time.time(), "status": st}, token=B)
    call(hub.url + "/api/station/jobs?wait=0")
    b = h.station("st-b")
    monkeypatch.setattr(h, "connected", lambda me=None: True)
    monkeypatch.setattr(h, "remote", lambda fn, *a, station=None, **kw:
                        sent.append(station) if fn == "set_channel_prefs" else None)
    hub.app.channels_check(force=True)
    wait_for(lambda: sent == [None] and not hub.app._chan_push["busy"])                  # the refused one: nothing
    monkeypatch.setattr(h, "taken", lambda: [h.station("t"), b])
    hub.app.channels_check(force=True)
    wait_for(lambda: "st-b" in sent)
    assert sent.count("st-b") == 1 and set(sent) == {None, "st-b"}


def wait_for(done) -> None:
    end = time.time() + 10
    while not done():
        assert time.time() < end
        time.sleep(0.02)


def test_a_refused_station_changes_nothing_but_its_row(hub):
    h = hub.app.hub
    events(hub, [1])
    call(hub.url + STATE, "POST", {"at": time.time(), "status": status(id="t")})
    enrol(h.stations, B, primary=False)

    def said() -> dict:
        me = h.station("t")
        return {**{k: copy.deepcopy(getattr(me, k)) for k in ("status", "last_seen", "last_state", "skew", "epoch", "seq",
                                                             "boot_id", "proc", "talkgroups", "errors")},
                "meta": h.app.mdb.db.execute("SELECT key, value FROM meta WHERE key NOT LIKE 'station_refus%' AND "
                                             "key != 'station_rows' ORDER BY key").fetchall(), "live": h.live.state(),
                "saved row": rows().get("t")}

    def rows() -> dict:                                     # (each station's last row, kept over a restart)
        got = h.app.mdb.db.execute("SELECT value FROM meta WHERE key = 'station_rows'").fetchone()
        return json.loads(got[0]) if got else {}
    was = said()
    st = status(id="st-b", version={"build": "b" * 40, "update": {"state": "updating", "phase": "switch", "since": 5.0}})
    assert call(hub.url + STATE, "POST", {"at": time.time(), "boot_id": "b1", "proc": "p1", "status": st,
                                          "talking": [{"channel": "Fireground 1", "since": time.time()}]},
                token=B)[1]["reason"] == "multi_station_off"
    assert events(hub, [1, 2], token=B)[0] == 409 and hub.applied == [1]
    assert said() == was
    b = h.station("st-b")
    t = b.turn()
    assert t["primary"] is False and t["connected"] is False and t["last_seen"] is None and t["reported"] is True
    assert t["update"]["active"] is True and (b.epoch, b.seq) == ("", 0) and b.live.state() == []
    row = h.station_live("st-b")
    assert row["state"] == "refused" and row["build"] == "b" * 40 and row["dongles"]["total"] == 5
    assert set(rows()) == {"t", "st-b"}                     # its row, and nothing else of it, is saved


# -- turn() ------------------------------------------------------------------------------------------------------------

def report(h, at=None, token=None, **kw) -> dict:
    """A state post of the hub's station, and its turn after it."""
    body = {"at": time.time() if at is None else at, "status": status(id="t", **kw)}
    assert call(h.url + STATE, "POST", body)[0] == 200
    return h.app.hub.station("t").turn()


def test_before_a_report_nothing_is_known(hub):
    call(hub.url + "/api/station/jobs?wait=0")
    t = hub.app.hub.station("t").turn()
    assert t["id"] == "t" and t["primary"] and t["connected"] and t["reported"] is False
    assert t["jobs"] is t["dongles"] is t["busy"] is t["build"] is t["boot_id"] is None
    assert t["update"]["active"] is None and t["update"]["result"] is None


def running() -> dict:
    """The recorded status with every receiver up."""
    st = status()
    for j in st["health"]["jobs"].values():
        j["state"] = "ok"
    for r in st["radios"]:
        r["state"] = "ok"
    st["health"]["recorder"].update(state="ok", expected=True)
    st["health"]["recorder"].pop("cc", None)
    for x in (*st["radios"], *st["sdr"]["sdrs"]):           # (the recording names the county's P25 job its own way)
        for k in ("label", "mode"):
            if x.get(k) == "County P25":
                x[k] = health.P25_JOB
    return {k: st[k] for k in ("health", "radios", "sdr")}


def test_a_job_works_as_the_coverage_alerts_say(hub):
    t = report(hub, **running())
    assert t["jobs"]["fm:Paging 1"] == {"assigned": True, "working": True, "why": ""}      # quiet: it works
    assert t["jobs"]["airband:Tower"]["working"] is True
    down = running()
    down["health"]["jobs"]["Paging 1"]["state"] = "down"
    t = report(hub, **down)
    st = hub.app.hub.status
    m = health.coverage_model(st)
    lost = health.job_lost(m, "Paging 1", m["processes"]["recorder"], None, st["health"]["jobs"])
    assert t["jobs"]["fm:Paging 1"] == {"assigned": True, "working": False, "why": lost[0]}
    assert t["jobs"]["fm:Fireground 1"]["working"] is True
    hub.app.hub.health_.active["cover:Paging 1"] = {"since": time.time(), "cause": "SDR gone"}   # its alert still on
    t = report(hub, **running())
    assert t["jobs"]["fm:Paging 1"]["working"] is False and "not settled" in t["jobs"]["fm:Paging 1"]["why"]


def test_a_lost_control_channel_and_its_talkgroups_do_not_work(hub):
    up = running()
    at = time.time()
    up["health"]["recorder"]["cc"] = {"rate": 0.0, "low_since": at - health.CC_LOST_S - 60}
    hub.app.hub.talkgroups = [{"tg": 101, "record": True}, {"tg": 102, "record": False}]
    jobs = report(hub, at=at, **up)["jobs"]
    county = next(k for k in jobs if k.startswith("p25:") and k.count(":") == 1)
    assert jobs[county]["working"] is False and "control channel" in jobs[county]["why"]
    assert jobs[f"{county}:101"] == jobs[county]
    assert jobs[f"{county}:102"] == {"assigned": False, "working": False, "why": "Record off"}


def test_dongles_ok_out_and_off(hub):
    up = running()
    a, b, c = up["sdr"]["sdrs"][:3]
    b["present"] = False
    c.update(mode="Off")
    d = report(hub, **up)["dongles"]
    name = lambda x: x.get("name") or x["serial"]  # noqa: E731
    assert d[name(a)] == {"ok": True, "why": ""}
    assert d[name(b)] == {"ok": False, "why": "gone"} and d[name(c)] == {"ok": None, "why": "off"}


def test_an_old_report_says_nothing_about_now(hub):
    report(hub, hold={"hard": []}, **running())
    me = hub.app.hub.station("t")
    t = me.turn(now=time.time() + hub.app.hub.offline_s + 1)
    assert t["busy"] is None and {j["working"] for j in t["jobs"].values()} == {None}
    assert {d["ok"] for d in t["dongles"].values()} == {None}


def test_busy(hub):
    t = report(hub, hold={"hard": ["page on Paging 1", "carrier open on Fireground 1, Tower", "2 talking"]}, **running())
    assert t["busy"] == [{"what": "page on Paging 1", "key": "fm:Paging 1"},
                         {"what": "carrier open on Fireground 1", "key": "fm:Fireground 1"},
                         {"what": "carrier open on Tower", "key": "airband:Tower"}, {"what": "2 talking", "key": None}]
    assert report(hub, hold={"hard": []})["busy"] == []
    for bad in (None, {}, [], {"hard": "x"}, {"hard": [1]}, 3):
        assert report(hub, hold=bad)["busy"] is None


def test_parts_of_the_hold_that_could_not_be_read(hub):
    assert report(hub, hold={"hard": [], "unread": ["radios"]})["busy"] is None
    assert report(hub, hold={"hard": ["2 talking"], "unread": ["radios"]})["busy"] == [{"what": "2 talking", "key": None}]
    assert report(hub, hold={"hard": [], "unread": []})["busy"] == []


def test_a_talker_and_a_page_since_the_last_status_are_busy(hub):
    assert report(hub, hold={"hard": [], "unread": []})["busy"] == []
    now = time.time()
    talker = {"key": "fm:FG1:7", "system": "fm", "channel": "Fireground 1", "radio_id": "7", "since": now, "talk_since": now}
    page = {"channel": "Paging 1", "started": now, "pairs": []}
    post = {"at": now, "talking": [talker, dict(talker, key="fm:FG1:8", ended=True, until=now + 9)],
            "paging": [page, dict(page, channel="Paging 2", ended=True, until=now + 9)]}
    assert call(hub.url + STATE, "POST", post)[0] == 200
    want = [{"what": "page on Paging 1", "key": "fm:Paging 1"}, {"what": "talking on Fireground 1", "key": "fm:Fireground 1"}]
    me = hub.app.hub.station("t")
    assert me.turn()["busy"] == want
    me.status["hold"] = {"hard": ["page on Paging 1"], "unread": []}
    assert me.turn()["busy"] == want                         # (said once)
    call(hub.url + STATE, "POST", {"at": now, "talking": [], "paging": []})
    me.status["hold"] = {"hard": [], "unread": []}
    assert me.turn()["busy"] == []


@pytest.mark.parametrize("new", [{"proc": "p2", "boot_id": "b1"}, {"proc": "p1", "boot_id": "b2"}])
def test_a_status_from_before_it_started_again_says_nothing(hub, new):
    post = {"at": time.time(), "proc": "p1", "boot_id": "b1",
            "status": status(id="t", hold={"hard": []}, version={"build": "a" * 40}, **running())}
    call(hub.url + STATE, "POST", post)
    me = hub.app.hub.station("t")
    assert me.turn()["jobs"] and me.turn()["busy"] == [] and me.turn()["build"] == "a" * 40
    call(hub.url + STATE, "POST", {"at": time.time(), **new})
    t = me.turn()
    assert t["build"] is None                                # (the build it ran before: this one may be the new)
    assert t["reported"] and t["jobs"] is t["dongles"] is t["busy"] is None
    call(hub.url + STATE, "POST", dict(post, **new))
    assert me.turn()["jobs"]


def test_a_status_it_cannot_read_is_never_working(hub):
    report(hub, **running())
    me = hub.app.hub.station("t")
    me.status = dict(me.status, health={"jobs": 3, "recorder": "x"}, radios="no", sdr={"sdrs": [{"name": ["x"]}], "groups": 1})
    t = me.turn()
    assert not any(j["working"] for j in (t["jobs"] or {}).values()) and t["busy"] is None


# -- its update --------------------------------------------------------------------------------------------------------

NEW, OLD = "c" * 40, "b" * 40


def upd(h, **u) -> dict:
    return report(h, version={"build": OLD, "update": u})["update"]


@pytest.mark.parametrize("state, active", [
    ("current", False), ("behind", False), ("deferred", False), ("failed", False), ("paused", False),
    ("failed-before", False), ("waiting", True), ("updating", True), ("resting", None), ("", None), (None, None), (7, None)])
def test_whether_it_is_updating(hub, state, active):
    assert upd(hub, state=state)["active"] is active


@pytest.mark.parametrize("result, kind", [
    ("ok", "ok"), ("rolled back", "rolled_back"), ("rolled back by hand", "rolled_back"), ("rollback failed", "failed"),
    ("no runtime change", "none"), ("build failed", "none"), ("something new", None), (None, None)])
def test_how_it_went(hub, result, kind):
    assert upd(hub, state="current", last={"at": 100.0, "result": result})["result"] == kind


def test_a_switch_begins_and_ends_on_the_hubs_clock_and_survives_a_takeover(tmp_path):
    h = run(tmp_path)
    now = time.time()
    report(h, at=now - 100, version={"build": OLD, "update": {"state": "updating", "phase": "switch", "since": now - 110,
                                                              "from": OLD, "to": NEW}})
    h = again(h, tmp_path)                                  # before the station is back
    call(h.url + "/api/station/jobs?wait=0")
    t = h.app.hub.station("t").turn()
    u = t["update"]
    assert t["reported"] is False and u["active"] is True and u["phase"] == "switch" and (u["from"], u["to"]) == (OLD, NEW)
    assert u["began"] == pytest.approx(now - 10, abs=5) and u["ended"] is None and u["result"] is None
    report(h, at=time.time() - 100, version={"build": NEW, "update": {"state": "current", "since": now - 60, "last": {
        "at": now - 170, "switch_at": now - 110, "seconds": 90.0, "result": "ok"}}})
    u = h.app.hub.station("t").turn()["update"]
    assert u["active"] is False and u["result"] == "ok"
    assert u["began"] == pytest.approx(now - 10, abs=5) and u["ended"] == pytest.approx(now + 20, abs=5)
    h.close()


def test_an_update_that_restarts_the_whole_pc(tmp_path):
    """The updater comes back with `last` still the attempt before: that one's "ok" is not this one's."""
    h = run(tmp_path)
    now = time.time()
    before = {"at": now - 9000, "switch_at": now - 8900, "seconds": 200.0, "result": "ok"}
    upd(h, state="updating", phase="switch", since=now - 60, last=before)
    h = again(h, tmp_path)
    for _ in range(2):
        u = upd(h, state="current", since=now - 5, last=before)
        assert u["active"] is False and u["result"] is None
        assert u["began"] == pytest.approx(now - 60, abs=5) and u["ended"] == pytest.approx(now - 5, abs=5)
        h = again(h, tmp_path)
    u = upd(h, state="failed", since=now, last={"at": now - 90, "switch_at": now - 60, "seconds": 88.0,
                                                "result": "rolled back"}, failed={NEW: {"at": now, "why": "no radio"}})
    assert u["result"] == "rolled_back" and u["failed"][NEW]["why"] == "no radio"
    h.close()


def test_an_update_not_read_after_the_restart_is_no_result(hub):
    """The updater's file can't be read for a moment: its empty word, then the old `last` again."""
    now = time.time()
    before = {"at": now - 9000, "switch_at": now - 8900, "seconds": 200.0, "result": "ok"}
    upd(hub, state="updating", phase="switch", since=now - 60, last=before)
    assert upd(hub)["result"] is None
    assert upd(hub, state="current", since=now - 5, last=before)["result"] is None
    assert upd(hub)["result"] is None
    assert upd(hub, state="current", since=now - 5, last=before)["result"] is None
    assert upd(hub, state="current", since=now, last=dict(before, at=now - 1))["result"] == "ok"


def test_while_it_builds_no_switch_has_begun(hub):
    now = time.time()
    last = {"at": now - 9000, "switch_at": now - 8900, "seconds": 200.0, "result": "ok"}
    for u in (upd(hub, state="updating", phase="build", since=now - 60, last=last), upd(hub, state="waiting", last=last)):
        assert u["active"] is True and u["began"] is u["ended"] is u["result"] is None


@pytest.mark.parametrize("late, put_right", [(0, 0), (30, 0), (0, 3600), (0, -3600)])
def test_a_result_counts_whatever_the_clock_did_since_the_switch(hub, late, put_right):
    """The post that said the switch came late, or the station's clock was put right during it."""
    now = time.time()
    before = {"at": now - 9000, "switch_at": now - 8900, "seconds": 200.0, "result": "ok"}
    report(hub, at=now - late, version={"build": OLD, "update": {"state": "updating", "phase": "switch",
                                                                 "since": now - 40, "last": before}})
    done = {"at": now - 100, "switch_at": now - 40, "seconds": 90.0, "result": "rolled back"}
    u = report(hub, at=now + put_right, version={"build": OLD, "update": {"state": "failed", "since": now, "last": done}})
    assert u["update"]["result"] == "rolled_back"


def test_a_later_attempt_counts_after_a_clock_that_was_ahead(hub):
    """The switch that was cut short said an hour ahead; the next attempt, on the right clock, is before it in numbers."""
    now = time.time()
    before = {"at": now - 9000, "switch_at": now - 8900, "seconds": 200.0, "result": "ok"}
    report(hub, at=now + 3600, version={"update": {"state": "updating", "phase": "switch", "since": now + 3500, "last": before}})
    assert upd(hub, state="current", since=now - 60, last=before)["result"] is None
    assert upd(hub, state="current", since=now, last={"at": now - 50, "switch_at": now - 40, "seconds": 45.0,
                                                      "result": "ok"})["result"] == "ok"


def test_a_deleted_station_leaves_no_update_behind(hub):
    upd(hub, state="updating", phase="switch", since=time.time())
    assert meta(hub, "station_update:t")
    move(hub, "t", "st-b")
    assert not meta(hub, "station_update:t") and hub.app.hub.station_states() == []


# -- old and new -------------------------------------------------------------------------------------------------------

def test_an_older_station_with_this_hub(hub):
    st = running()
    assert "hold" in status()                                # (the recorded status is this build's)
    body = {"at": time.time(), "status": {k: v for k, v in {**status(id="t"), **st}.items() if k != "hold"}}
    assert call(hub.url + STATE, "POST", body)[0] == 200
    t = hub.app.hub.station("t").turn()
    assert t["busy"] is None and t["jobs"]["fm:Paging 1"]["working"] is True


def test_this_station_says_its_hold_beside_what_it_said_before(tmp_path):
    """An older hub leaves a key it doesn't know alone (statusshape.py: only known keys are checked)."""
    from sizeup.app import make_app
    from sizeup.cloud import statusshape
    app = make_app(station_cfg(tmp_path, "http://127.0.0.1:9"))
    try:
        st = app.link.status()
        assert st["hold"] == {"hard": station_hold(app)["hard"], "unread": []} and statusshape.problem(st) is None
        app.link.outbox.add("page", {"id": "p1"})
        assert app.link.status()["hold"]["hard"][-1] == "1 page(s) not at the hub yet"
    finally:
        app.stop()


def _raise(*_a, **_kw):
    raise RuntimeError("cannot be read")


@pytest.mark.parametrize("part, broken", [
    ("pages", lambda a: setattr(a, "paging_state", _raise)), ("radios", lambda a: setattr(a, "radio_status", _raise)),
    ("talkers", lambda a: setattr(a.live, "state", _raise)), ("speech-to-text", lambda a: setattr(a.stt, "stats", _raise)),
    ("dispatches", lambda a: setattr(a.cad.store, "one", _raise)),
    ("emergency windows", lambda a: setattr(a.cad.alarms.windows, "state", _raise)),
    ("outbox", lambda a: setattr(a.link.outbox, "_waiting", _raise))])
def test_a_part_the_station_cannot_read_is_named_and_the_updater_waits_for_nothing_more(part, broken):
    n = SimpleNamespace
    app = n(paging_state=list, radio_status=list, live=n(state=list), stt=n(stats=dict, busy=lambda catchup: 0),
            cad=n(store=n(one=lambda *a: None), alarms=n(windows=n(state=lambda now: []))),
            link=n(outbox=n(_waiting=lambda kind: 0)))
    said = lambda: StationLink.hold(n(app=app, outbox=app.link.outbox))  # noqa: E731
    was = station_hold(app)
    assert said() == {"hard": [], "unread": []}
    broken(app)
    assert said() == {"hard": [], "unread": [part]}
    assert station_hold(app) == was == {"hard": [], "stt": 0, "said": []}


def test_the_contract_lists_the_key():
    schema = json.loads((Path(__file__).parent.parent / "contracts/schemas/station-state.schema.json").read_text())
    assert schema["$defs"]["status"]["properties"]["hold"]["required"] == ["hard", "unread"]
