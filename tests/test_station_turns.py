"""One station updates at a time (#1618, sizeup/cloud/turns.py): pretend stations that all want the same build at once."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from sizeup.cloud import autoupdate, turns

A, B, C = "a" * 40, "b" * 40, "c" * 40


class Db(dict):
    def put(self, key, value):
        if self.get("full"):
            raise OSError("disk full")
        self[key] = value


class Station:
    """What StationState.turn() says of it."""

    def __init__(self, sid, *jobs, primary=False):
        self.id, self.status = sid, {}
        self.v = {"id": sid, "primary": primary, "connected": True, "reported": True, "build": A, "proc": "p1",
                  "jobs": {k: {"assigned": True, "working": True, "why": ""} for k in jobs}, "busy": [],
                  "update": {"active": False, "state": "current", "phase": None, "to": None, "hold": None, "failed": {},
                             "began": None, "ended": None, "result": None}}

    def turn(self, now=None):
        return self.v

    def job(self, key, working):
        self.v["jobs"][key]["working"] = working

    def wants(self, sha=B):
        self.v["update"].update(state="deferred", to=sha, active=False, hold={"phase": "turn", "why": ""})

    def switches(self, now):
        self.v["update"].update(state="updating", phase="switch", active=True, began=now, ended=None, result=None, hold=None)

    def came(self, now, build=B, result="ok"):
        self.v.update(build=build, proc=self.v["proc"] + "x")
        self.v["update"].update(state="current" if result == "ok" else "failed", phase=None, active=False, ended=now, result=result)
        if result != "ok":
            self.v["update"]["failed"] = {B: {"why": "x"}}


@pytest.fixture
def fleet():
    """Two stations on the same channels and a third with one of its own; `one` is the primary."""
    f = SimpleNamespace(t=1000.0, db=Db(), log=[])
    f.one = Station("one", "fm:Fire", "fm:Police", primary=True)
    f.two = Station("two", "fm:Fire", "fm:Police")
    f.three = Station("three", "fm:Harbor")
    f.all = [f.one, f.two, f.three]
    f.new_hub = lambda: turns.Turns(f.db, lambda: f.all, log=f.log.append, clock=lambda: f.t)
    f.turns = f.new_hub()

    def post(after=5.0):
        """Every station posts once: who may go."""
        f.t += after
        f.words = {s.id: f.turns.word(s) for s in f.all}
        return [sid for sid, w in f.words.items() if w.get("for")]
    f.post = post

    def switch(s, **kw):
        s.switches(f.t)
        f.post()
        s.came(f.t, **kw)
    f.switch = switch
    return f


def test_all_want_it_at_once_and_one_at_a_time_goes_the_least_important_first(fleet):
    for s in fleet.all:
        s.wants()
    order = []
    for _ in range(200):
        go = fleet.post()
        assert len(go) <= 1
        if go:
            s = next(s for s in fleet.all if s.id == go[0])
            order.append(s.id)
            fleet.switch(s)
            assert fleet.post() == []                        # healthy for a while before the next one
    assert order == ["three", "two", "one"] and fleet.turns.held is None


def test_one_station_gets_no_turns(fleet):
    fleet.all[1:] = []
    fleet.one.wants()
    fleet.post()
    assert fleet.words == {"one": {"on": False}}


def test_nobody_goes_when_the_station_that_covers_is_down(fleet):
    fleet.two.wants()
    fleet.three.v["build"] = B
    fleet.one.job("fm:Police", False)
    assert fleet.post() == []
    fleet.one.job("fm:Police", None)                         # not known: not cover
    assert fleet.post() == []
    fleet.one.job("fm:Police", True)
    fleet.three.v["connected"] = False                       # the redundancy is thin already
    assert fleet.post() == []
    fleet.three.v["connected"] = True
    assert fleet.post() == ["two"]


def test_a_turn_not_begun_is_taken_back_when_the_cover_goes(fleet):
    fleet.three.v["build"] = B
    fleet.two.wants()
    assert fleet.post() == ["two"] and fleet.post() == ["two"]
    fleet.one.job("fm:Fire", False)
    assert fleet.post() == [] and fleet.turns.held is None
    fleet.one.job("fm:Fire", True)
    assert fleet.post() == ["two"]


def test_a_station_that_switches_without_a_turn_holds_the_others(fleet):
    fleet.one.switches(fleet.t)                              # by hand
    fleet.two.wants()
    assert fleet.post() == []


@pytest.mark.parametrize("result", ["rolled_back", "failed"])
def test_a_build_that_goes_wrong_stops_for_the_others_until_the_hub_moves_on(fleet, result):
    for s in fleet.all:
        s.wants()
    assert fleet.post() == ["three"]
    fleet.switch(fleet.three, build=A, result=result)
    for _ in range(3000):
        assert fleet.post() == []
    for s in fleet.all:
        s.wants(C)
    assert fleet.post() == ["three"]


def test_a_job_that_does_not_come_back_stops_it_and_goes_on_once_it_does(fleet):
    fleet.two.wants()
    fleet.one.wants()
    fleet.three.v["build"] = B
    assert fleet.post() == ["two"]
    fleet.two.v["jobs"]["fm:Police"]["working"] = False
    fleet.switch(fleet.two)
    for _ in range(400):
        assert fleet.post() == []
    assert fleet.turns.stop["station"] == "two"
    fleet.two.job("fm:Police", True)
    assert fleet.post() == ["one"]


def test_a_turn_nobody_uses_runs_out(fleet):
    fleet.three.wants()
    assert fleet.post() == ["three"]
    fleet.three.v["connected"] = False
    fleet.three.v["proc"] = "p2"                             # (sizeup alone started again: still waiting for quiet)
    fleet.t += turns.TURN_S
    fleet.turns.word(fleet.two)                              # (it says nothing any more)
    assert fleet.turns.held is None and fleet.turns.stop is None


def test_one_that_never_comes_back_from_its_switch(fleet):
    fleet.three.wants()
    fleet.post()
    fleet.three.switches(fleet.t)
    fleet.post()
    fleet.three.v["connected"] = False
    fleet.two.wants()
    assert fleet.post(turns.SWITCH_S) == [] and fleet.turns.stop["station"] == "three"


def test_a_new_hub_knows_whose_turn_it_is_and_waits_for_every_station(fleet):
    fleet.three.wants()
    fleet.two.wants()
    fleet.one.v["build"] = B
    assert fleet.post() == ["three"]
    fleet.turns = fleet.new_hub()
    assert fleet.post() == ["three"]                         # still its turn
    fleet.switch(fleet.three)
    fleet.turns = fleet.new_hub()
    fleet.one.v["reported"] = False
    for _ in range(30):
        assert fleet.post() == []
    fleet.one.v["reported"] = True
    assert fleet.post() == ["two"]


def test_no_turn_that_is_not_written_down(fleet):
    fleet.three.wants()
    fleet.db["full"] = "1"
    assert fleet.post() == [] and fleet.turns.held is None


def test_a_station_that_stays_behind_does_not_hold_the_rest_for_ever(fleet):
    fleet.one.wants()                                        # two and three want nothing, and say nothing about it
    assert fleet.post() == [] and "goes first" in fleet.words["one"]["why"]
    assert fleet.post(turns.FIRST_S) == ["one"]
    fleet.turns._keep(None, None)
    fleet.two.v["update"]["state"] = fleet.three.v["update"]["state"] = "paused"
    fleet.turns = fleet.new_hub()
    assert fleet.post() == ["one"]


def test_the_reason_it_waits_names_no_station_and_no_channel(fleet):
    fleet.two.wants()
    fleet.one.job("fm:Police", False)
    fleet.post()
    why = fleet.words["two"]["why"]
    assert why and not any(x in why for x in ("one", "two", "three", "Police")) or why.startswith("no other station")
    assert "Police" not in why and any("fm:Police" in line for line in fleet.log)


# -- the station's side: Watch writes the hub's word, the updater reads it ------------------------------------------------

@pytest.fixture
def side(tmp_path):
    want = tmp_path / "update-wanted"
    now = SimpleNamespace(t=0.0)
    w = autoupdate.Watch(own=A, run_dir=str(tmp_path), state_path=str(tmp_path / "s"), log=print)
    u = autoupdate.Updater(autoupdate.Paths(opt=tmp_path / "opt", want=want, state=tmp_path / "state.json", log=tmp_path / "log"))
    want.write_text(B + "\n")
    return SimpleNamespace(w=w, u=u, want=want, turn=tmp_path / "update-turn", now=now)


def test_the_updater_goes_only_on_its_own_turn(side):
    side.w.turn({"on": True, "why": "another station has its turn"})
    assert side.u.read_turn(B) == ("turn", "another station has its turn")
    side.w.turn({"on": True, "for": B, "left": 900.0})
    assert side.u.read_turn(B) == ("", "") and side.u.read_turn(C)[0] == "turn"
    side.w.turn({"on": True, "for": B, "left": -1.0})
    assert side.u.read_turn(B)[0] == "turn"
    side.w.turn({"on": False})
    assert side.u.read_turn(B) == ("", "")


def test_a_hub_without_turns_changes_nothing(side):
    side.w.turn(None)
    assert side.u.read_turn(B) == ("", "")


def test_no_word_from_the_hub_no_switch(side):
    side.w.turn({"on": True, "for": B, "left": 900.0})
    old = side.turn.stat().st_mtime - 2 * autoupdate.TURN_MAX_AGE_S
    os.utime(side.turn, (old, old))
    os.utime(side.want, (old, old))
    assert side.u.read_turn(B) == ("turn", "no word from the hub")


def test_a_station_from_before_turns_goes_as_ever(side):
    assert side.u.read_turn(B) == ("", "")                   # it writes none
    side.w.turn({"on": True, "why": "x"})
    old = side.turn.stat().st_mtime - 2 * autoupdate.TURN_MAX_AGE_S
    os.utime(side.turn, (old, old))                          # its successor's, before a rollback; the build it wants is new
    assert side.u.read_turn(B) == ("", "")


@pytest.mark.parametrize("text", ["", "{", "[]", '{"on": 1}', json.dumps({"on": True, "for": B, "until": "x", "why": ""})])
def test_a_word_that_can_not_be_read_is_no_turn(side, text):
    side.turn.write_text(text)
    assert side.u.read_turn(B)[0] == "turn"


def test_the_updater_asks_when_all_else_is_ready_and_says_so(side, monkeypatch):
    u, slept = side.u, []
    monkeypatch.setattr(u, "settings", lambda: {})
    monkeypatch.setattr(u, "hold", lambda: {"hard": [], "stt": 0, "text": ""})
    monkeypatch.setattr(u, "urgent", lambda *a: "urgent")     # it shortens the waits, never this one
    side.w.turn({"on": True, "why": "another station has its turn"})

    def sleep(s):
        slept.append(u.load()["hold"])
        side.w.turn({"on": True, "for": B, "left": 900.0})
    monkeypatch.setattr(u, "sleep", sleep)
    go, how = u.pick_moment(dict(u.load(), state="deferred", to=B), "t", A, B, B, False)
    assert go and slept[0]["phase"] == "turn" and slept[0]["why"] == "another station has its turn" and len(slept) == 1


# -- the real hub ---------------------------------------------------------------------------------------------------------

def test_a_hub_with_one_station_says_it_gives_no_turns(tmp_path):
    from tests.test_cloud import HubRun, call, hub_cfg
    from tests.test_station_view import status
    cfg = hub_cfg(tmp_path)
    h = HubRun(cfg)

    def post():
        code, answer = call(h.url + "/api/station/state", "POST", {"at": 0, "status": status(id="t")}, token=cfg.cloud_token)
        assert code == 200, answer
        return answer["turn"]
    try:
        assert post() == {"on": False}
        taken = h.app.hub.taken
        h.app.hub.turns.members = lambda: [*taken(), Station("other", "fm:Fire")]
        assert post() == {"on": True, "why": ""}
    finally:
        h.close()
