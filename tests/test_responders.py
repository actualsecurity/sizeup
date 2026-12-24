"""sizeup/responders.py (#1223): answers, duty and in-the-area, without routes. Invented people and places."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from sizeup import responders as R
from sizeup.cloud.hubstore import MonitorDb
from sizeup.fence import FencedWrite
from tests import openapi_spec as oas
from tests.test_cad import make_cad
from tests.test_incident_sources import T0, Rig

PEOPLE = (("Casey", "platform_admin", 1), ("Jordan", "dispatcher", 1), ("Val", "viewer", 1), ("Gone", "viewer", 0),
          ("member@example.org", "viewer", 1))


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class Blob:
    def __init__(self):
        self.data, self.tag, self.puts, self.fail = None, None, 0, False

    def get(self):
        if self.fail:
            raise OSError("down")
        return self.data, self.tag

    def put(self, data, tag):
        if self.fail:
            raise OSError("down")
        if tag != self.tag:
            raise R.BlobChanged()
        self.puts += 1
        self.data, self.tag = data, str(self.puts)
        return self.tag


def add_people(cad) -> dict:
    ids = {}
    with cad.store.tx() as db:
        for name, role, active in PEOPLE:
            cur = db.execute("INSERT INTO operators (name, role, active, created_at, updated_at, email, callsign) VALUES "
                             "(?, ?, ?, 0, 0, ?, ?)", (name, role, active, f"{name.split('@')[0].lower()}@example.org",
                                                       name[:2].upper()))
            ids[name.split("@")[0].lower()] = str(cur.lastrowid)
    return ids


class Hub:
    def __init__(self, tmp_path, cad=None, clock=None, blob=None):
        self.clock = clock or Clock()
        self.cad = cad or make_cad(tmp_path, clock=self.clock)
        self.id = add_people(self.cad)
        self.mdb = MonitorDb(tmp_path / "hub.sqlite")
        self.blob = blob or Blob()
        self.r = R.Responders(self.mdb, R.CadPeople(self.cad.store), R.CadCalls(self.cad.store), self.blob, self.clock)
        self.seq = 0

    def call(self, n=1, status="active") -> int:
        with self.cad.store.tx() as db:
            return db.execute("INSERT INTO incidents (number, type, status, created_at, source) VALUES (?, 'STRU', ?, ?, 'manual')",
                              (f"T-{n}", status, self.clock())).lastrowid

    def set_status(self, iid, status):
        with self.cad.store.tx() as db:
            db.execute("UPDATE incidents SET status = ?, closed_at = ? WHERE id = ?",
                       (status, self.clock() if status in ("closed", "dismissed") else None, iid))

    def nxt(self, seq):
        if seq is None:
            self.seq += 1
            return self.seq
        return seq

    def answer(self, iid, who="val", status="responding", to="station", eta=None, seq=None, age=0, phone="p1"):
        body = {"status": status, "seq": self.nxt(seq), "age_s": age}
        if to is not None and status != "not_coming":
            body["to"] = to
        if eta is not None:
            body["eta_s"] = eta
        return self.r.set_response(self.id[who], phone, iid, body)

    def duty(self, on=True, who="val", until=None, seq=None, age=0, phone="p1"):
        body = {"on": on, "seq": self.nxt(seq), "age_s": age}
        if until is not None:
            body["until"] = until
        return self.r.set_duty(self.id[who], phone, body)

    def share(self, sharing="on", who="val", phone="p1", seq=None, age=0):
        return self.r.set_sharing(self.id[who], phone, {"sharing": sharing, "seq": self.nxt(seq), "age_s": age})

    def report(self, inside=True, who="val", phone="p1", seq=None, age=0):
        return self.r.report_area(self.id[who], phone, {"inside": inside, "seq": self.nxt(seq), "age_s": age})

    def listed(self, iid):
        return [(x["person"]["name"], x["status"]) for x in self.r.responders(iid, self.id["val"])["items"]]

    def inside(self):
        return [x["person"]["name"] for x in self.r.area(self.id["casey"], "c1")["items"]]

    def tables(self):
        return {r[0] for r in self.mdb.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


# -- off by default ------------------------------------------------------------------------------------------------

def test_nothing_in_the_hub_uses_it_yet():
    root = Path(R.__file__).parent
    users = [p.name for p in root.rglob("*.py")
             if p != Path(R.__file__) and re.search(r"(import|from sizeup[\w.]*) .*\bresponders\b", p.read_text())]
    assert users == []                                   # the handlers' PR changes this, with its flags


def test_reading_and_constructing_make_no_table(hub):
    iid = hub.call()
    assert hub.r.responders(iid, hub.id["val"])["items"] == [] and hub.r.duty(hub.id["val"])["items"] == []
    assert hub.inside() == []
    assert not {t for t in hub.tables() if t.startswith("responder_")} and hub.blob.puts == 0


# -- answers -------------------------------------------------------------------------------------------------------

def test_answer_counts_and_who_is_shown(hub):
    iid = hub.call()
    res = hub.answer(iid, eta=300)
    assert res["result"] == "applied" and res["current"]["eta_at"] == T0 + 300
    hub.answer(iid, "casey", "arrived", "scene")
    hub.answer(iid, "jordan", "not_coming")
    hub.answer(iid, "member", to="scene")
    got = hub.r.responders(iid, hub.id["val"])
    assert got["counts"] == {"to_station": 1, "to_scene": 1, "arrived": 1, "not_coming": 1}
    assert got["mine"]["person"] == {"id": hub.id["val"], "name": "Val", "callsign": "VA"}
    assert "@" not in json.dumps(got)                    # an unnamed account has an empty name, never its email


def test_arrived_keeps_where_they_were_going(hub):
    iid = hub.call()
    hub.answer(iid, to="scene")
    assert hub.answer(iid, status="arrived", to=None)["current"]["to"] == "scene"


@pytest.mark.parametrize("body", [{"status": "responding"}, {"status": "not_coming", "to": "scene"},
                                  {"status": "arrived", "eta_s": 5}, {"status": "responding", "to": "station",
                                                                      "eta_s": 7201}, {"status": "here"}])
def test_bad_answers(hub, body):
    with pytest.raises(R.Invalid):
        hub.r.set_response(hub.id["val"], "p1", hub.call(), {**body, "seq": 1, "age_s": 0})


@pytest.mark.parametrize("over", [{"seq": 0}, {"seq": True}, {"age_s": -1}, {"age_s": 86401}, {"age_s": float("nan")}])
def test_bad_order(hub, over):
    with pytest.raises(R.Invalid):
        hub.r.set_duty(hub.id["val"], "p1", {"on": True, "seq": 1, "age_s": 0, **over})


def test_retries(hub):
    iid = hub.call()
    hub.answer(iid, seq=5, eta=60)
    hub.clock.t += 30
    again = hub.answer(iid, seq=5, eta=60, age=30)
    assert again["result"] == "unchanged" and again["current"]["updated_at"] == T0
    with pytest.raises(R.SeqReused):
        hub.answer(iid, status="arrived", seq=5)
    hub.set_status(iid, "closed")
    assert hub.answer(iid, seq=5, eta=60)["result"] == "unchanged"       # recognised before the call's state
    with pytest.raises(R.CallClosed):
        hub.answer(iid, seq=6)
    assert hub.mdb.db.execute("SELECT COUNT(*) FROM responder_changes").fetchone()[0] == 1


def test_one_phone_goes_by_seq_two_phones_by_the_tap(hub):
    iid = hub.call()
    hub.answer(iid, status="arrived", seq=9)
    assert hub.answer(iid, seq=8)["result"] == "superseded"
    assert hub.answer(iid, seq=8)["result"] == "superseded"               # and its retry
    hub.clock.t += 100
    late = hub.answer(iid, status="not_coming", phone="p2", seq=1, age=200)     # tapped before the arrival
    assert late["result"] == "superseded" and late["current"]["status"] == "arrived"
    assert hub.answer(iid, status="not_coming", phone="p2", seq=2)["result"] == "applied"
    assert hub.listed(iid) == [("Val", "not_coming")]
    assert hub.answer(iid, status="arrived", seq=9)["result"] == "superseded"   # a retry of an overtaken one


def test_responding_ends_two_hours_after_the_later_of_tap_and_eta(hub):
    iid = hub.call()
    hub.answer(iid, "val", eta=600)
    hub.answer(iid, "casey")
    hub.answer(iid, "jordan", "arrived")
    hub.clock.t = T0 + R.RESPONDING_S
    assert hub.listed(iid) == [("Jordan", "arrived"), ("Val", "responding")]
    hub.clock.t = T0 + R.RESPONDING_S + 600
    assert hub.listed(iid) == [("Jordan", "arrived")]


def test_a_closed_call_reads_as_at_the_close(hub):
    iid = hub.call()
    hub.answer(iid)
    hub.clock.t += 60
    hub.set_status(iid, "closed")
    hub.clock.t += 30 * 86400
    got = hub.r.responders(iid, hub.id["val"])
    assert got["open"] is False and got["counts"]["to_station"] == 1
    hub.set_status(iid, "active")                                       # reopened: since expired
    assert hub.listed(iid) == []


def test_no_call_and_inactive(hub):
    with pytest.raises(R.NoSuchCall):
        hub.answer(999)
    iid = hub.call()
    with pytest.raises(R.Inactive):
        hub.answer(iid, "gone")
    with pytest.raises(R.Inactive):
        hub.duty(who="gone")
    with pytest.raises(R.Inactive):
        hub.share(who="gone")


def test_a_deactivated_person_drops_off_and_their_rows_stay(hub):
    iid = hub.call()
    hub.answer(iid)
    hub.duty()
    hub.share()
    hub.report()
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET active = 0 WHERE id = ?", (int(hub.id["val"]),))
    assert hub.listed(iid) == [] and hub.r.duty(hub.id["casey"])["items"] == [] and hub.inside() == []
    hub.r.sweep()
    assert b"inside" not in hub.blob.data
    assert hub.mdb.db.execute("SELECT sharing FROM responder_sharing").fetchone()[0] == "off"
    assert hub.mdb.db.execute("SELECT COUNT(*) FROM responder_changes").fetchone()[0] == 2
    with hub.cad.store.tx() as db:                                      # back again: answers show, sharing stays off
        db.execute("UPDATE operators SET active = 1 WHERE id = ?", (int(hub.id["val"]),))
    assert hub.listed(iid) == [("Val", "responding")] and hub.inside() == []


# -- duty ----------------------------------------------------------------------------------------------------------

def test_duty_open_ended_ends_after_a_day(hub):
    res = hub.duty()
    assert res["current"] == {"on": True, "since": T0, "until": T0 + R.DUTY_S, "updated_at": T0}
    hub.clock.t += 3600
    hub.duty(who="casey", until=T0 + 7200)
    assert hub.duty(until=T0 + 40000)["current"]["since"] == T0           # extending keeps since
    assert [x["person"]["name"] for x in hub.r.duty(hub.id["val"])["items"]] == ["Val", "Casey"]
    hub.clock.t = T0 + 40000
    got = hub.r.duty(hub.id["val"])
    assert got["items"] == [] and got["mine"]["on"] is False and got["mine"]["until"] is None


def test_duty_rules(hub):
    with pytest.raises(R.Invalid):
        hub.duty(until=T0 - 1)
    with pytest.raises(R.Invalid):
        hub.duty(False, until=T0 + 60)
    hub.clock.t += 600
    res = hub.duty(until=T0 + 60, age=600)                                # arrives after its own end
    assert res["result"] == "applied" and res["current"]["on"] is False
    assert hub.duty(False, seq=50)["result"] == "applied"
    assert hub.duty(seq=40)["result"] == "superseded"


# -- two cards of one call -----------------------------------------------------------------------------------------

def _two_cards(tmp_path):
    rig = Rig(tmp_path)
    page = rig.page()
    rig.at(20)
    rig.feed.put("B1", type="ALARM", location="400 Sample St", units=("E60",), times={"dispatched": T0 + 10})
    rig.poll()
    county = [i for i in rig.incidents() if i["id"] != page["id"]][0]
    return rig, Hub(tmp_path, cad=rig.cad, clock=rig.clock), page["id"], county["id"]


def test_merged_cards_read_together_and_undo_takes_them_back(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    hub.answer(page, "val", seq=1)
    hub.answer(page, "casey", "arrived", seq=1)
    rig.at(60)
    hub.answer(county, "val", "not_coming", seq=2)
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    for card in (page, county):                                          # one list, each person once, latest tap
        assert sorted(hub.listed(card)) == [("Casey", "arrived"), ("Val", "not_coming")]
        assert hub.r.responders(card, hub.id["val"])["open"] is True
    assert hub.answer(page, "val", "arrived", seq=3)["current"]["status"] == "arrived"   # an old push's card: taken
    late = hub.answer(county, "val", seq=1, phone="p1", age=60)
    assert late["result"] == "superseded" and late["current"]["status"] == "arrived"
    rig.cad.sources.unmerge_page(page, "Lt. Test")
    assert sorted(hub.listed(page)) == [("Casey", "arrived"), ("Val", "arrived")]
    assert hub.listed(county) == [("Val", "not_coming")]


def test_a_nested_page_is_part_of_its_call_until_separated(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    with rig.cad.store.tx() as db:                       # #1228's columns (not on this branch's base)
        cols = [r[1] for r in db.execute("PRAGMA table_info(page_merges)")]
        for name, kind in (("nested", "INTEGER NOT NULL DEFAULT 0"), ("separate_at", "REAL")):
            if name not in cols:
                db.execute(f"ALTER TABLE page_merges ADD COLUMN {name} {kind}")
        db.execute("DELETE FROM page_merges WHERE card_id = ?", (page,))
        db.execute("INSERT INTO page_merges (card_id, into_id, ref, offered_at, nested) VALUES (?, ?, 'p', 0, 1)",
                   (page, county))
    hub.answer(page)
    assert hub.listed(county) == [("Val", "responding")]
    hub.set_status(county, "closed")                     # the row stays, the page is its own card again: still open
    assert hub.listed(county) == []
    assert hub.answer(page, "casey")["result"] == "applied"
    hub.set_status(county, "active")
    with rig.cad.store.tx() as db:
        db.execute("UPDATE page_merges SET nested = 0, separate_at = 1 WHERE card_id = ?", (page,))
    assert hub.listed(county) == [] and sorted(hub.listed(page)) == [("Casey", "responding"), ("Val", "responding")]


def test_a_folded_duplicate_reads_with_the_kept_call(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM", location="12 Example Ave", units=("E60",), times={"dispatched": T0})
    rig.feed.put("B2", type="ALARM", location="400 Sample St", units=("E62",), times={"dispatched": T0 + 30})
    rig.poll()
    a, b = rig.incidents()
    hub = Hub(tmp_path, cad=rig.cad, clock=rig.clock)
    hub.answer(b["id"])
    rig.at(60)
    rig.feed.change("A1", aliases=("B2",), units=("E60", "E62"))
    rig.poll()
    assert hub.listed(a["id"]) == hub.listed(b["id"]) == [("Val", "responding")]
    assert hub.r.responders(b["id"], hub.id["val"])["open"] is True


# -- in the area ---------------------------------------------------------------------------------------------------

def test_area_opt_in_report_and_expiry(hub):
    with pytest.raises(R.AreaOff):
        hub.report()
    assert hub.share()["current"] == {"sharing": "on", "this_device": True, "inside": None, "reported_at": None,
                                      "expires_at": None}
    res = hub.report(age=60)
    assert res["current"]["inside"] is True and res["current"]["expires_at"] == T0 - 60 + R.AREA_S
    assert hub.inside() == ["Val"]
    hub.report(False)
    assert hub.inside() == []
    hub.report()
    hub.clock.t = T0 + R.AREA_S
    assert hub.inside() == [] and hub.r.area(hub.id["val"], "p1")["mine"]["inside"] is None
    assert hub.report(age=R.AREA_S)["result"] == "superseded" and hub.inside() == []


def test_area_keeps_no_history_and_no_value_in_sqlite(hub):
    hub.share()
    hub.report()
    hub.report(False)
    assert json.loads(hub.blob.data)["people"][hub.id["val"]]["inside"] is False
    hub.share("off")
    assert json.loads(hub.blob.data)["people"] == {}
    for table in hub.tables():
        cols = [r[1] for r in hub.mdb.db.execute(f"PRAGMA table_info({table})")]
        assert "inside" not in cols
    assert not [1 for t in hub.tables() if t == "responder_changes"
                for _ in hub.mdb.db.execute("SELECT * FROM responder_changes")]
    assert hub.mdb.db.execute("SELECT COUNT(*) FROM responder_sharing").fetchone()[0] == 1


def test_area_one_reporting_phone(hub):
    hub.share(phone="p1")
    hub.report(phone="p1")
    with pytest.raises(R.OtherDevice):
        hub.report(phone="p2")
    hub.clock.t += 10
    res = hub.share(phone="p2", seq=1)
    assert res["current"]["this_device"] and res["current"]["inside"] is None and hub.inside() == []
    with pytest.raises(R.OtherDevice):
        hub.report(phone="p1")
    hub.report(phone="p2")
    assert hub.share("paused", phone="p1")["current"]["this_device"] is False    # any phone pauses
    assert hub.inside() == []
    hub.share("on", phone="p2")
    hub.report(phone="p2")
    hub.r.device_revoked("p2")
    assert hub.inside() == [] and hub.r.area(hub.id["val"], "p2")["mine"]["sharing"] == "off"


def test_area_order_and_retries(hub):
    hub.share(seq=1)
    hub.report(seq=3)
    assert hub.report(seq=3)["result"] == "unchanged"
    with pytest.raises(R.SeqReused):
        hub.report(False, seq=3)
    assert hub.report(False, seq=2)["result"] == "superseded" and hub.inside() == ["Val"]
    assert hub.share(seq=1)["result"] == "unchanged" and hub.inside() == ["Val"]
    with pytest.raises(R.SeqReused):
        hub.share("off", seq=1)
    hub.share("paused", seq=4)
    assert hub.share("on", seq=2)["result"] == "superseded"
    hub.clock.t += 100
    assert hub.share("on", phone="p2", seq=1, age=200)["result"] == "superseded"      # tapped before the pause


@pytest.mark.parametrize("extra", [{"lat": 1.0}, {"accuracy": 3}])
def test_area_refuses_any_other_field(hub, extra):
    hub.share()
    with pytest.raises(R.Invalid):
        hub.r.report_area(hub.id["val"], "p1", {"inside": True, "seq": 2, "age_s": 0, **extra})


def test_area_store_down_is_a_503_and_the_retry_finishes_the_pause(hub):
    hub.share(seq=1)
    hub.report(seq=2)
    hub.blob.fail = True
    with pytest.raises(R.Unavailable):
        hub.share("paused", seq=3)
    with pytest.raises(R.Unavailable):
        hub.inside()                                           # never a guess while the store is down
    hub.blob.fail = False
    assert hub.inside() == []                                  # hidden, even before the object is rewritten
    assert hub.share("paused", seq=3)["result"] == "unchanged"
    assert json.loads(hub.blob.data)["people"] == {}


def test_area_without_a_store(tmp_path):
    hub = Hub(tmp_path)
    hub.r.blob = None
    with pytest.raises(R.Unavailable):
        hub.share()


def test_two_writers_of_the_object_do_not_undo_each_other(hub):
    hub.share(who="val", seq=1)
    hub.share(who="casey", phone="c1", seq=1)
    other = R.Responders(hub.mdb, hub.r.people, hub.r.calls, hub.blob, hub.clock)
    hub.report(who="val", seq=2)
    other.report_area(hub.id["casey"], "c1", {"inside": True, "seq": 2, "age_s": 0})
    hub.report(False, who="val", seq=3)                        # hub's cached copy is stale: compare-and-swap
    assert set(json.loads(hub.blob.data)["people"]) == {hub.id["val"], hub.id["casey"]}


# -- history, the fence, the CAD ------------------------------------------------------------------------------------

def test_history_is_kept_a_year(hub):
    iid = hub.call()
    hub.answer(iid)
    hub.duty(until=T0 + 3 * R.KEEP_S, who="casey")
    hub.duty()
    hub.clock.t = T0 + R.KEEP_S + 1
    hub.duty(who="jordan")
    hub.r.sweep()
    left = sorted(r[0] for r in hub.mdb.db.execute("SELECT person FROM responder_changes"))
    assert left == sorted([hub.id["casey"], hub.id["jordan"]])          # casey's duty still runs


def test_a_task_that_is_not_the_leader_writes_nothing(hub):
    iid = hub.call()
    hub.share(seq=1)
    hub.answer(iid, seq=2)
    before = (list(hub.mdb.db.iterdump()), hub.blob.data)
    hub.mdb.may_write = lambda: False
    for write in (lambda: hub.answer(iid, seq=2), lambda: hub.answer(iid, seq=3), lambda: hub.duty(),
                  lambda: hub.share("off"), lambda: hub.report(), lambda: hub.r.sweep(),
                  lambda: hub.r.forget(hub.id["val"])):
        with pytest.raises(FencedWrite):
            write()
    assert (list(hub.mdb.db.iterdump()), hub.blob.data) == before
    assert hub.listed(iid) == [("Val", "responding")]


def test_leadership_lost_inside_a_write_leaves_nothing(hub):
    iid = hub.call()
    hub.answer(iid, seq=1)
    answers = iter([True])
    hub.mdb.may_write = lambda: next(answers, False)          # the leader when asked, not when the row is written
    with pytest.raises(FencedWrite):
        hub.answer(iid, status="arrived", seq=2)
    hub.mdb.may_write = lambda: True
    assert hub.listed(iid) == [("Val", "responding")]
    assert hub.answer(iid, status="arrived", seq=2)["result"] == "applied"    # the retry, once, on the leader


def test_the_same_write_from_many_threads_is_kept_once(hub):
    iid = hub.call()
    got = []
    threads = [threading.Thread(target=lambda: got.append(hub.answer(iid, seq=7)["result"])) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(got) == ["applied"] + ["unchanged"] * 7


def test_the_cad_is_only_read_so_state_polls_cost_nothing_more(hub):
    """The console's state is rebuilt when the CAD's revision or change count moves: no write here moves either, and
    none takes the CAD's write lock."""
    iid = hub.call()

    def mark():
        db = hub.cad.store.db
        return hub.cad.store.rev, db.total_changes, db.execute("PRAGMA data_version").fetchone()[0]

    before = mark()
    hub.answer(iid)
    hub.duty()
    hub.share()
    hub.report()
    hub.r.responders(iid, hub.id["val"])
    hub.r.duty(hub.id["val"])
    hub.inside()
    hub.r.sweep()
    assert mark() == before


# -- the shapes are the spec's -------------------------------------------------------------------------------------

def test_every_result_fits_the_spec(hub):
    """What a handler sends: the method's result with server_time (and rev, boundary) added."""
    def fits(name, value):
        f = oas.SPEC_DIR / f"schemas/{name}.yaml"
        schema = oas.bundle(yaml.safe_load(f.read_text()), f)
        assert [e.message for e in Draft202012Validator(schema).iter_errors(value)] == [], name

    iid = hub.call()
    now, rev = {"server_time": hub.clock()}, {"rev": "0" * 16}
    fits("ResponseResult", {**hub.answer(iid, eta=60), **now})
    fits("ResponseList", {**hub.r.responders(iid, hub.id["val"]), **now, **rev})
    fits("DutyResult", {**hub.duty(), **now})
    fits("DutyRoster", {**hub.r.duty(hub.id["val"]), **now, **rev})
    fits("AreaResult", {**hub.share(), **now})
    fits("AreaResult", {**hub.report(), **now})
    fits("Area", {**hub.r.area(hub.id["val"], "p1"), "boundary": None, **now, **rev})
