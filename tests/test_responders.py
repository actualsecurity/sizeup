"""sizeup/responders.py (#1223): answers, duty and in-the-area, without routes. Invented people and places."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from unittest import mock

import pytest
import yaml
from jsonschema import Draft202012Validator

from sizeup import responders as R
from sizeup.cloud.hubstore import MonitorDb
from sizeup.fence import FencedWrite
from tests import openapi_spec as oas
from tests.test_cad import make_cad
from tests.test_dispatch_modes import AutoRig
from tests.test_page_feed_score import FEED_AT, PAGE as FEED_PAGE, lost_number, places
from tests.test_page_fuzzy_match import DISTRICT_STREETS, feed, gas_page
from tests.test_incident_sources import T0, Rig
from tests.test_page_nest import nested as card_of
from tests.test_page_nest import scene, streets  # noqa: F401 - the made-up street map, for every test here
from tests.test_street_only import feed_event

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
            return db.execute("INSERT INTO incidents (number, type, status, created_at, accepted_at, source) VALUES "
                              "(?, 'STRU', ?, ?, ?, 'manual')",
                              (f"T-{n}", status, self.clock(), None if status == "queued" else self.clock())).lastrowid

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
        return [(x["person"]["name"], x["status"]) for x in self.r.responders(iid, self.id["val"], "p1")["items"]]

    def inside(self):
        return [x["person"]["name"] for x in self.r.area(self.id["casey"], "c1")["items"]]

    def tables(self):
        return {r[0] for r in self.mdb.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


# -- off by default ------------------------------------------------------------------------------------------------

def test_only_the_apps_api_uses_it():
    root = Path(R.__file__).parent
    users = sorted(p.name for p in root.rglob("*.py")
                   if re.search(r"from sizeup\.responders import|import sizeup\.responders|from sizeup import .*\bresponders\b",
                                p.read_text()))
    # behind the `responders`, `area` and `chief_cars` flags, off
    assert users == ["area_blob.py", "chiefcars.py", "manning.py", "responding.py", "wire.py"]


def test_reading_and_constructing_make_no_table(hub):
    iid = hub.call()
    assert hub.r.responders(iid, hub.id["val"], "p1")["items"] == [] and hub.r.duty(hub.id["val"], "p1")["items"] == []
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
    got = hub.r.responders(iid, hub.id["val"], "p1")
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
    got = hub.r.responders(iid, hub.id["val"], "p1")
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
    assert hub.listed(iid) == [] and hub.r.duty(hub.id["casey"], "p1")["items"] == [] and hub.inside() == []
    hub.r.sweep()
    hub.r.reconcile()
    assert b"inside" not in hub.blob.data
    assert hub.mdb.db.execute("SELECT sharing FROM responder_sharing").fetchone()[0] == "off"
    assert hub.mdb.db.execute("SELECT COUNT(*) FROM responder_changes").fetchone()[0] == 2
    with hub.cad.store.tx() as db:                                      # back again: answers show, sharing stays off
        db.execute("UPDATE operators SET active = 1 WHERE id = ?", (int(hub.id["val"]),))
    assert hub.listed(iid) == [("Val", "responding")] and hub.inside() == []


# -- duty ----------------------------------------------------------------------------------------------------------

def test_duty_open_ended_ends_after_a_day(hub):
    res = hub.duty()
    assert res["current"] == {"on": True, "since": T0, "until": T0 + R.DUTY_S, "updated_at": T0, "place": None}
    hub.clock.t += 3600
    hub.duty(who="casey", until=T0 + 7200)
    assert hub.duty(until=T0 + 40000)["current"]["since"] == T0           # extending keeps since
    assert [x["person"]["name"] for x in hub.r.duty(hub.id["val"], "p1")["items"]] == ["Val", "Casey"]
    hub.clock.t = T0 + 40000
    got = hub.r.duty(hub.id["val"], "p1")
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
        assert hub.r.responders(card, hub.id["val"], "p1")["open"] is True
    assert hub.answer(page, "val", "arrived", seq=3)["current"]["status"] == "arrived"   # an old push's card: taken
    late = hub.answer(county, "val", seq=1, phone="p1", age=60)
    assert late["result"] == "superseded" and late["current"]["status"] == "arrived"
    rig.cad.sources.unmerge_page(page, "Lt. Test")
    assert sorted(hub.listed(page)) == [("Casey", "arrived"), ("Val", "arrived")]
    assert hub.listed(county) == [("Val", "not_coming")]


def _nested(tmp_path):
    """The real thing (#1228): the county's alarm, then a page saying its address wrong, shown inside the call's card."""
    rig, county, page = scene(tmp_path, "47 Dummerford Avenue", dt=30)
    assert card_of(rig, page)["into"] == county
    return rig, Hub(tmp_path, cad=rig.cad, clock=rig.clock), page, county


def _second_call(rig) -> int:
    """A second county call the page could be: nesting takes the page back out (maybe_other)."""
    return feed_event(rig, "A2", "47 PATTERNWOOD AVE", ("PCFD",), typ="ALARM/RESD", dt=35)


def _sql(rig, sql, *args):
    with rig.cad.store.tx() as db:
        db.execute(sql, args)


# each way #1228 stops showing a nested page inside its call
ENDS = {
    "the run has left the feed": "UPDATE source_reports SET gone_at = 1 WHERE incident_id = :county",
    "a second page joins the call": "INSERT INTO source_reports (source, ref, rank, label, incident_id, first_seen, "
                                    "updated_at, data, merged_into) VALUES ('paging', 'x', 1000, 'Paging', :county, 0, 0, "
                                    "'{}', '')",
    "a unit on the page's card": "INSERT INTO assignments (incident_id, unit_id, assigned_at) VALUES (:page, "
                                 "(SELECT id FROM units LIMIT 1), 0)",
    "someone notes the page's card": "INSERT INTO events (incident_id, at, kind, text, operator) VALUES (:page, 0, 'note', "
                                     "'x', '')",
    "the page's card is accepted": "UPDATE incidents SET status = 'pending' WHERE id = :page",
    "the call was closed and reopened": "INSERT INTO events (incident_id, at, kind, text, operator) VALUES (:county, 0, "
                                        "'reopened', 'x', '')",
}


def _end(rig, how, page, county):
    with rig.cad.store.tx() as db:
        db.execute(ENDS[how], {"page": page, "county": county})


def _both(hub, county, page, who="Val"):
    """What each card says of them."""
    return [dict(hub.listed(c)).get(who) for c in (county, page)]


@pytest.mark.parametrize("how", sorted(ENDS))
@pytest.mark.parametrize("answered", ["on the county card", "on the page card"])
def test_cards_that_were_one_call_stay_one_for_the_answers(tmp_path, how, answered):
    rig, hub, page, county = _nested(tmp_path)
    hub.answer(county if answered == "on the county card" else page)
    _end(rig, how, page, county)
    assert hub.r.calls.family(page)[0] == page            # its own card again
    assert _both(hub, county, page) == ["responding", "responding"]


@pytest.mark.parametrize("how", sorted(ENDS))
@pytest.mark.parametrize("last", ["page", "county"])
def test_the_latest_tap_on_either_card_counts_on_both(tmp_path, how, last):
    rig, hub, page, county = _nested(tmp_path)
    hub.r.settle()                                        # nobody has answered or looked
    _end(rig, how, page, county)
    first, then = (county, page) if last == "page" else (page, county)
    hub.answer(first)
    assert _both(hub, county, page) == ["responding", "responding"]
    rig.at(100)
    hub.answer(then, status="not_coming")
    assert _both(hub, county, page) == ["not_coming", "not_coming"]
    rig.at(120)
    late = hub.answer(first, age=60)                      # tapped before the "not coming", sent after
    assert late["result"] == "superseded" and late["current"]["status"] == "not_coming"
    hub.set_status(county, "closed")
    rig.at(140)
    hub.answer(page, status="arrived", to=None)           # the page's card is still open: the county's record is not
    assert _both(hub, county, page) == ["not_coming", "arrived"]


@pytest.mark.parametrize("ended", [False, True])
def test_separate_in_between_gives_each_card_its_own(tmp_path, ended):
    rig, hub, page, county = _nested(tmp_path)
    hub.answer(county)
    hub.answer(page, "casey")
    assert _both(hub, county, page) == ["responding", "responding"]
    if ended:
        rig.cad.sources.separate_page(page, "Lt. Test")
    else:                                                          # a write half done: nested stays 1
        _sql(rig, "UPDATE page_merges SET separate_at = 1 WHERE card_id = ?", page)
    assert _both(hub, county, page) == ["responding", None]
    assert _both(hub, county, page, "Casey") == [None, "responding"]
    rig.at(100)
    hub.answer(page, status="not_coming")
    assert _both(hub, county, page) == ["responding", "not_coming"]
    hub.answer(county, "casey", "arrived")
    assert _both(hub, county, page, "Casey") == ["arrived", "responding"]


def _taken_out(rig, page, county, why):
    """#1228 takes the page back out of the county's card for good, for this reason, by its own code."""
    rig.cad.sources._pop(page, why)
    assert rig.cad.store.one("SELECT why FROM page_full WHERE card_id = ?", (page,))["why"] == why


def _shown_as_one(tmp_path):
    """Val answered on the county card, Casey on the page card, while the two were one; the clock then moves on."""
    rig, hub, page, county = _nested(tmp_path)
    hub.answer(county)
    hub.answer(page, "casey")
    assert _both(hub, county, page) == ["responding"] * 2 and _both(hub, county, page, "Casey") == ["responding"] * 2
    rig.at(60)
    return rig, hub, page, county


@pytest.mark.parametrize("why", ["never", "no row"])
def test_a_page_nothing_was_taken_out_of_stays_linked(tmp_path, why):
    rig, hub, page, county = _shown_as_one(tmp_path)
    if why == "never":
        _taken_out(rig, page, county, why)
    else:
        _sql(rig, "UPDATE page_merges SET nested = 0 WHERE card_id = ?", page)
    rig.at(100)
    hub.answer(page, status="not_coming")
    hub.answer(county, "casey", "arrived")
    assert _both(hub, county, page) == ["not_coming"] * 2 and _both(hub, county, page, "Casey") == ["arrived"] * 2


def test_separated_is_two_calls(tmp_path):
    rig, hub, page, county = _shown_as_one(tmp_path)
    rig.cad.sources.separate_page(page, "Lt. Test")
    assert _both(hub, county, page) == ["responding", None]
    assert _both(hub, county, page, "Casey") == [None, "responding"]


@pytest.fixture(params=["maybe_other", "person", "call_over", "", "a reason added later"])
def undecided(request, tmp_path):
    rig, hub, page, county = _shown_as_one(tmp_path)
    _taken_out(rig, page, county, request.param)
    rig.at(100)
    return rig, hub, page, county


def test_undecided_nobody_vanishes(undecided):
    _, hub, page, county = undecided
    assert _both(hub, county, page) == ["responding"] * 2 and _both(hub, county, page, "Casey") == ["responding"] * 2


@pytest.mark.parametrize("card", ["county", "page"])
def test_undecided_a_tap_from_before_delivered_after_counts_on_both(undecided, card):
    _, hub, page, county = undecided                       # taken out at T0+60, now T0+100
    hub.answer({"county": county, "page": page}[card], status="not_coming", age=50)
    assert _both(hub, county, page) == ["not_coming"] * 2


def test_undecided_a_new_answer_on_the_page_is_the_pages_only(undecided):
    _, hub, page, county = undecided
    hub.answer(page, "jordan")
    assert _both(hub, county, page, "Jordan") == [None, "responding"]


def test_undecided_not_coming_on_the_page(undecided):
    _, hub, page, county = undecided
    hub.answer(page, status="not_coming")                  # Val's answer was given on the county card: it stays there
    assert _both(hub, county, page) == ["responding", "not_coming"]
    hub.answer(page, "casey", "not_coming")                # Casey's was given on the page: replaced, on both
    assert _both(hub, county, page, "Casey") == [None, "not_coming"]


def test_undecided_a_new_answer_on_the_county_card(undecided):
    _, hub, page, county = undecided
    hub.answer(county, status="not_coming")                # replaces the answer that counted on both
    assert _both(hub, county, page) == ["not_coming", None]
    hub.answer(county, "casey", "arrived")                 # Casey's was given on the page: still the page's too
    assert _both(hub, county, page, "Casey") == ["arrived", "responding"]


def test_undecided_then_one_again(undecided):
    rig, hub, page, county = undecided
    hub.answer(page, status="not_coming")
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    assert _both(hub, county, page) == ["not_coming"] * 2 and _both(hub, county, page, "Casey") == ["responding"] * 2


@pytest.mark.parametrize("status", ["responding", "not_coming"])
@pytest.mark.parametrize("taken_out", [True, False], ids=["taken out, then merged", "merged from the nest"])
def test_a_page_merged_into_another_call_takes_none_of_its_answers_back(tmp_path, taken_out, status):
    """Nested in call A, merged by a person into call B: A and B never read each other's answers."""
    rig, hub, page, a = _nested(tmp_path)
    hub.answer(a, "val", "arrived")
    hub.answer(page, "casey")                                      # on the page's card, while it was shown in A
    if taken_out:
        b = _second_call(rig)
        assert card_of(rig, page) is None
        assert rig.cad.store.one("SELECT why FROM page_full WHERE card_id = ?", (page,))["why"] == "maybe_other"
    else:                                                          # a second call it could be, the look not yet run
        hub.r.settle()
        with mock.patch.object(rig.cad.sources, "settle_nested"), mock.patch.object(rig.cad.sources, "_recheck_safe"):
            b = _second_call(rig)
        assert card_of(rig, page)["into"] == a
    rig.cad.sources.merge_page(page, b, "Lt. Test")
    rig.at(100)
    hub.answer(b, "val", status)
    hub.answer(b, "jordan", status)
    hub.r.settle()
    assert sorted(hub.listed(a)) == [("Val", "arrived")]
    assert sorted(hub.listed(b)) == sorted([("Casey", "responding"), ("Jordan", status), ("Val", status)])
    assert sorted(hub.listed(page)) == sorted(hub.listed(b))       # the page's card is B's now
    mine = hub.r.responders(a, hub.id["val"], "p1")["mine"]
    assert mine["status"] == "arrived"


def test_a_page_with_a_page_full_row_is_not_shown_inside_anything(tmp_path):
    rig, hub, page, county = _nested(tmp_path)
    _sql(rig, "INSERT INTO page_full (card_id, at) VALUES (?, 0)", page)          # nested still 1: a write half done
    assert hub.r.calls.family(page)[0] == page


def test_an_answer_older_than_its_incident_is_another_calls(tmp_path):
    hub = Hub(tmp_path)
    iid = hub.call()
    hub.answer(iid, seq=9)
    _sql(hub, "UPDATE incidents SET created_at = created_at + 100 WHERE id = ?", iid)    # the id, used again
    hub.clock.t += 200
    assert hub.listed(iid) == [] and hub.answer(iid, seq=1)["result"] == "applied"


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
    assert hub.r.responders(b["id"], hub.id["val"], "p1")["open"] is True


# -- in the area ---------------------------------------------------------------------------------------------------

def test_area_opt_in_report_and_no_expiry(hub):
    with pytest.raises(R.AreaOff):
        hub.report()
    assert hub.share()["current"] == {"sharing": "on", "this_device": True, "inside": None, "reported_at": None,
                                      "expires_at": None, "updated_at": T0}
    res = hub.report(age=60)
    assert res["current"]["inside"] is True and res["current"]["expires_at"] is None
    assert hub.inside() == ["Val"]
    hub.report(False)
    assert hub.inside() == []
    hub.report()
    hub.clock.t = T0 + 30 * R.AREA_S
    assert hub.inside() == ["Val"] and hub.r.area(hub.id["val"], "p1")["mine"]["inside"] is True
    hub.report(False)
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
    assert hub.inside() == []                                  # the pause is already known
    hub.clock.t += R.BLOB_RELOAD_S
    with pytest.raises(R.Unavailable):
        hub.inside()                                           # never an old guess while the store is down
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
    hub.duty(who="casey")
    hub.duty()
    hub.clock.t = T0 + R.KEEP_S + 1
    hub.duty(who="jordan")
    hub.r.sweep()
    left = sorted(r[0] for r in hub.mdb.db.execute("SELECT person FROM responder_changes"))
    assert left == [hub.id["jordan"]]
    assert hub.mdb.db.execute("SELECT COUNT(*) FROM responder_linked").fetchone()[0] == 0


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
    hub.r.responders(iid, hub.id["val"], "p1")
    hub.r.duty(hub.id["val"], "p1")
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
    fits("ResponseList", {**hub.r.responders(iid, hub.id["val"], "p1"), **now, **rev})
    fits("DutyResult", {**hub.duty(), **now})
    fits("DutyRoster", {**hub.r.duty(hub.id["val"], "p1"), **now, **rev})
    fits("AreaResult", {**hub.share(), **now})
    fits("AreaResult", {**hub.report(), **now})
    fits("Area", {**hub.r.area(hub.id["val"], "p1"), "boundary": None, **now, **rev})


# -- after the review ----------------------------------------------------------------------------------------------

def test_until_is_at_most_a_week_and_never_overflows(hub):
    assert hub.duty(until=T0 + R.DUTY_MAX_S)["result"] == "applied"
    for bad in (T0 + R.DUTY_MAX_S + 1, 10**400):
        with pytest.raises(R.Invalid):
            hub.duty(until=bad)


def test_on_again_from_the_same_phone_keeps_in(hub):
    hub.share()
    hub.report()
    assert hub.share()["current"]["inside"] is True and hub.inside() == ["Val"]


@pytest.mark.parametrize("stop", ["off", "paused"])
def test_stopping_leaves_nothing_even_with_a_stale_copy(hub, stop):
    other = R.Responders(hub.mdb, hub.r.people, hub.r.calls, hub.blob, hub.clock)
    hub.share()
    assert other.area(hub.id["casey"], "c1")["items"] == []      # the other task's copy: nothing
    hub.report()
    other.set_sharing(hub.id["val"], "p1", {"sharing": stop, "seq": 50, "age_s": 0})
    assert json.loads(hub.blob.data)["people"] == {}


def test_standing_down_is_taken_after_a_counter_starts_over(hub):
    iid = hub.call()
    hub.answer(iid, seq=50)
    hub.duty(seq=51)
    hub.share(seq=52)
    hub.report(seq=53)
    hub.clock.t += 600
    assert hub.answer(iid, seq=1)["result"] == "superseded"              # coming again: counts on from last_seq
    res = hub.answer(iid, status="not_coming", seq=1)                    # even on a seq it used
    assert res["result"] == "applied" and res["last_seq"] == 52         # (reports: only in area answers)
    assert hub.answer(iid, status="not_coming", seq=1)["result"] == "unchanged"
    assert hub.duty(False, seq=2)["result"] == "applied"
    assert hub.report(False, seq=3)["result"] == "applied" and hub.inside() == []
    assert hub.share("off", seq=4)["current"]["sharing"] == "off"
    assert hub.duty(seq=54)["result"] == "applied"


def test_a_late_stand_down_within_the_margin_is_still_superseded(hub):
    iid = hub.call()
    hub.answer(iid, seq=5, status="arrived")
    hub.clock.t += 20
    assert hub.answer(iid, status="not_coming", seq=4, age=5)["result"] == "superseded"


def test_every_answer_says_the_last_seq_and_when_it_changed(hub):
    iid = hub.call()
    assert hub.r.duty(hub.id["val"], "p1")["last_seq"] is None
    hub.answer(iid, seq=7)
    assert hub.r.responders(iid, hub.id["val"], "p1")["last_seq"] == 7
    assert hub.r.responders(iid, hub.id["val"], "p2")["last_seq"] is None
    assert hub.share(seq=8)["current"]["updated_at"] == T0 and hub.report(seq=9)["last_seq"] == 9


def test_one_phone_two_cards_the_later_tap_wins(tmp_path):
    rig, hub, page, county = _nested(tmp_path)
    hub.answer(county, status="not_coming", seq=1)
    rig.at(120)
    assert hub.answer(page, seq=2, age=110)["result"] == "superseded"      # tapped before the county's
    assert hub.listed(county) == [("Val", "not_coming")]


def test_the_latest_tap_not_the_latest_row(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    rig.at(100)
    hub.answer(county, status="arrived", seq=1)
    hub.answer(page, seq=2, age=50)                                       # a later row, an earlier tap
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    assert hub.listed(county) == [("Val", "arrived")]


def test_times_count_from_the_tap(hub):
    iid = hub.call()
    assert hub.answer(iid, eta=300, age=100)["current"]["eta_at"] == T0 - 100 + 300
    assert hub.duty(age=100)["current"]["until"] == T0 - 100 + R.DUTY_S


def test_a_retry_after_the_close_answers_as_at_the_close(hub):
    iid = hub.call()
    hub.answer(iid, seq=1)
    hub.set_status(iid, "closed")
    hub.clock.t += 30 * 86400
    assert hub.answer(iid, seq=1)["current"]["status"] == "responding"


def test_a_lapsed_duty_does_not_carry_since(hub):
    hub.duty(until=T0 + 60)
    hub.clock.t += 3600
    assert hub.duty()["current"]["since"] == T0 + 3600


@pytest.mark.parametrize("over", [{"gen": "other"}, {"device": "p9"}])
def test_only_this_switch_ons_value_from_this_phone_counts(hub, over):
    hub.share()
    hub.report()
    data = json.loads(hub.blob.data)
    data["people"][hub.id["val"]].update(over)
    hub.blob.data = json.dumps(data).encode()
    hub.clock.t += R.BLOB_RELOAD_S
    assert hub.inside() == []


def test_an_old_value_stays_at_the_next_write(hub):
    hub.share()
    hub.share(who="casey", phone="c1")
    hub.report()
    hub.clock.t += R.AREA_S
    hub.report(who="casey", phone="c1")
    assert set(json.loads(hub.blob.data)["people"]) == {hub.id["val"], hub.id["casey"]}


def test_the_cached_copy_is_read_again(hub):
    other = R.Responders(hub.mdb, hub.r.people, hub.r.calls, hub.blob, hub.clock)
    hub.share()
    assert hub.inside() == []
    other.report_area(hub.id["val"], "p1", {"inside": True, "seq": 9, "age_s": 0})
    assert hub.inside() == []
    hub.clock.t += R.BLOB_RELOAD_S
    assert hub.inside() == ["Val"]


def test_revoking_a_phone_turns_off_only_its_owner(hub):
    hub.share()
    hub.share(who="casey", phone="c1")
    hub.report()
    hub.report(who="casey", phone="c1")
    hub.r.device_revoked("p1")
    assert hub.inside() == ["Casey"]


def test_a_revoke_waits_for_no_store(hub):
    hub.share()
    hub.report()
    hub.blob.fail = True
    hub.r.device_revoked("p1")
    assert hub.inside() == []
    hub.blob.fail = False
    hub.r.reconcile()
    assert json.loads(hub.blob.data)["people"] == {}


def test_leadership_lost_before_the_area_object_is_written(hub):
    hub.share()
    before = hub.blob.data
    answers = iter([True])
    hub.mdb.may_write = lambda: next(answers, False)
    with pytest.raises(FencedWrite):
        hub.report()
    assert hub.blob.data == before


# -- where on duty (#1254) -----------------------------------------------------------------------------------------

SITES = [{"id": "example-1", "name": "Example Engine Co. 1", "ll": [20.0, 10.0]},
         {"name": "No id", "ll": [20.0, 10.0]},
         {"id": "example-2", "name": "Example Ladder Co. 2", "ll": [20.5, 10.5]}]


@pytest.fixture
def at(hub):
    """The hub with invented firehouses: at(place="example-1") puts Val on duty."""
    sites = [dict(s) for s in SITES]
    hub.r.places = lambda: sites

    def on(who="val", phone="p1", seq=None, age=0, on_=True, **kw):
        body = {"on": on_, "seq": hub.nxt(seq), "age_s": age, **kw}
        return hub.r.set_duty(hub.id[who], phone, body)
    on.sites, on.hub = sites, hub
    return on


def shown(hub, who="val"):
    mine = hub.r.duty(hub.id[who], "p1")["mine"]
    return mine["place"] and mine["place"]["name"]


def test_the_firehouses_are_listed_in_the_files_order_without_those_with_no_id(at):
    assert at.hub.r.duty(at.hub.id["val"], "p1")["places"] == [
        {"id": "example-1", "name": "Example Engine Co. 1", "lat": 10.0, "lon": 20.0},
        {"id": "example-2", "name": "Example Ladder Co. 2", "lat": 10.5, "lon": 20.5}]


def test_changing_only_the_place_keeps_since_and_until(at):
    first = at(place="example-1", until=T0 + 3600)["current"]
    at.hub.clock.t += 600
    now = at(place="example-2")["current"]
    assert (now["since"], now["until"], now["updated_at"]) == (first["since"], first["until"], T0 + 600)
    assert now["place"] == {"id": "example-2", "name": "Example Ladder Co. 2"}
    assert at.hub.r.duty(at.hub.id["casey"], "c1")["items"][0]["place"] == now["place"]
    # without a place: "on" again is what it was, another 24 h, and the place stays
    again = at()["current"]
    assert again["until"] == at.hub.clock() + R.DUTY_S and again["place"] == now["place"]


@pytest.mark.parametrize("nowhere", [None, "", "no-such-house", "x" * 500])
def test_no_place_and_an_unknown_one_never_lose_the_duty(at, nowhere):
    at(place="example-1")
    got = at(place=nowhere)
    assert got["result"] == "applied" and got["current"]["on"] and got["current"]["place"] is None


def test_an_empty_place_is_the_same_as_null_so_a_retry_stays_one(at):
    at(seq=1, place=None)
    assert at(seq=1, place="")["result"] == "unchanged"


def test_off_clears_it_and_is_never_refused_for_it(at):
    at(place="example-1")
    got = at(on_=False, place=7)
    assert got["result"] == "applied" and got["current"]["place"] is None
    assert at()["current"]["place"] is None                          # on again: nothing is remembered
    with pytest.raises(R.Invalid):
        at(place=7)


def test_the_place_is_part_of_what_a_seq_stood_for(at):
    at(seq=1, place="example-1")
    assert at(seq=1, place="example-1", age=5)["result"] == "unchanged"
    for other in ({"place": "example-2"}, {"place": None}, {}):
        with pytest.raises(R.SeqReused):
            at(seq=1, **other)


def test_two_phones_the_later_tap_names_the_place(at):
    at(place="example-1", phone="p1")
    at.hub.clock.t += 100
    at(place="example-2", phone="p2")
    late = at(place="example-1", phone="p1", age=50)                 # tapped before p2's, delivered after
    assert late["result"] == "superseded" and late["current"]["place"]["id"] == "example-2"


def test_a_firehouse_reworded_shows_its_new_name_and_one_removed_the_name_it_had(at):
    at(place="example-1")
    at.sites[0]["name"] = "Example Engine & Hose 1"
    assert shown(at.hub) == "Example Engine & Hose 1"
    del at.sites[0]
    assert shown(at.hub) == "Example Engine Co. 1"
    assert at()["current"]["place"]["id"] == "example-1"             # still on duty there, until they say otherwise
    assert at(place="example-1")["current"]["place"] is None         # it can't be chosen again


def test_the_real_firehouses_each_have_an_id_of_their_own():
    from sizeup.cad.mapview import load_firehouses
    ids = [f.get("id") for f in load_firehouses()]
    assert all(ids) and len(set(ids)) == len(ids) and all(re.fullmatch(r"[a-z0-9-]{1,32}", i) for i in ids)


def test_a_new_place_without_until_is_judged_as_of_the_tap(at):
    """On duty for an hour; the place changed 10 minutes before the end with no signal, delivered 30 minutes after."""
    at(place="example-1", until=T0 + 3600)
    at.hub.clock.t = T0 + 3600 + 1800
    got = at(place="example-2", age=1800 + 600)
    assert got["result"] == "applied"
    assert got["current"] == {"on": False, "since": None, "until": None, "updated_at": T0 + 3000, "place": None}
    assert at.hub.r.duty(at.hub.id["casey"], "c1")["items"] == []                  # no new 24 h
    stored = at.hub.mdb.db.execute("SELECT body FROM responder_changes ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert json.loads(stored)["until"] == T0 + 3600 and json.loads(stored)["place"]["id"] == "example-2"


def test_new_hours_without_a_place_keep_it_also_one_since_taken_off_the_list(at):
    at(place="example-1", until=T0 + 3600)
    del at.sites[0]
    got = at(until=T0 + 7200)["current"]
    assert (got["since"], got["until"]) == (T0, T0 + 7200)
    assert got["place"] == {"id": "example-1", "name": "Example Engine Co. 1"}


# -- the hub attaches a page card to a call ----------------------------------------------------------------------------


def _swept(tmp_path):
    """Separate cards: the county's event had one engine when the page came. The county then adds the rest, and the hub
    moves the page onto the call and dismisses its card (sources._sweep_pages)."""
    rig = AutoRig(tmp_path)
    county = feed(rig, units=("E61",))
    rig.at(6 * 60)
    page = rig.page("p1", gas_page(where="220 Samplewerth Place, between Specimen Street and the dead end"))["id"]
    assert page != county

    def attach():
        rig.at(6 * 60 + 30)
        rig.feed.change("A1", location="20 SAMPLEWORTH PL, RYE BROOK (REAR)")
        rig.poll()
        rig.at(7 * 60)
        rig.feed.change("A1", units=("E61", "E58", "L30"))
        rig.poll()
    return rig, Hub(tmp_path, cad=rig.cad, clock=rig.clock), page, county, attach


def _read_again(tmp_path, monkeypatch):
    """Separate cards: the first reading of the page had no place. Its repeat names one, and the hub moves it onto the
    county's call and dismisses the card (sources.rematch_page)."""
    lost_number(monkeypatch)
    rig = AutoRig(tmp_path)
    places(rig)
    county = feed_event(rig, "A1", FEED_AT, ("E60",), typ="INVEST/GAS-ODOR")
    rig.at(90)
    page = rig.page("p1", "Port Chester Fire Department, full response, inside odor of gas.")["id"]
    assert page != county

    def attach():
        rig.at(100)
        assert rig.page("p2", FEED_PAGE)["id"] == county
    return rig, Hub(tmp_path, cad=rig.cad, clock=rig.clock), page, county, attach


@pytest.mark.parametrize("path", ["the county's update", "the page read again"])
def test_a_card_the_hub_attaches_to_the_call_takes_its_answers_there(tmp_path, monkeypatch, streets, path):
    if path == "the county's update":
        streets(DISTRICT_STREETS)
    rig, hub, page, county, attach = _swept(tmp_path) if path == "the county's update" \
        else _read_again(tmp_path, monkeypatch)
    hub.answer(county, "jordan")
    hub.answer(page, "casey")
    hub.answer(page, "val", "not_coming")
    assert sorted(hub.listed(county)) == [("Jordan", "responding")]          # two cards, two calls so far
    attach()
    assert rig.cad.store.incident(page)["status"] == "dismissed"
    assert rig.cad.store.one("SELECT 1 AS x FROM page_merges WHERE merged_at IS NOT NULL") is None
    want = [("Casey", "responding"), ("Jordan", "responding"), ("Val", "not_coming")]
    assert sorted(hub.listed(county)) == want and sorted(hub.listed(page)) == want
    assert page in hub.r.calls.linked(0)


# -- nobody who stood down shows as responding again ---------------------------------------------------------------------


def _stood_down(tmp_path):
    """Val: responding on call A, then "not coming" on the page's card shown inside A."""
    rig, hub, page, a = _nested(tmp_path)
    hub.answer(a)
    rig.at(60)
    hub.answer(page, status="not_coming")
    assert _both(hub, a, page) == ["not_coming"] * 2
    rig.at(70)
    return rig, hub, page, a


def _anew(rig, hub, call):
    rig.at(200)
    hub.answer(call)
    assert dict(hub.listed(call))["Val"] == "responding"


@pytest.mark.parametrize("taken_out", [True, False], ids=["taken out, then merged", "merged from the nest"])
def test_a_stand_down_still_counts_after_a_merge_into_another_call(tmp_path, taken_out):
    rig, hub, page, a = _stood_down(tmp_path)
    if taken_out:
        b = _second_call(rig)
    else:
        hub.r.settle()
        with mock.patch.object(rig.cad.sources, "settle_nested"), mock.patch.object(rig.cad.sources, "_recheck_safe"):
            b = _second_call(rig)
    rig.cad.sources.merge_page(page, b, "Lt. Test")
    assert _both(hub, a, b) == ["not_coming"] * 2
    assert hub.r.responders(a, hub.id["val"], "p1")["counts"]["not_coming"] == 1
    _anew(rig, hub, a)
    assert dict(hub.listed(b))["Val"] == "not_coming"


@pytest.mark.parametrize("taken_out", [True, False], ids=["after it came back out", "from the nest"])
def test_a_stand_down_still_counts_after_separate(tmp_path, taken_out):
    rig, hub, page, a = _stood_down(tmp_path)
    if taken_out:
        _second_call(rig)
        assert card_of(rig, page) is None
    rig.cad.sources.separate_page(page, "Lt. Test")
    assert _both(hub, a, page) == ["not_coming"] * 2
    _anew(rig, hub, a)
    assert _both(hub, a, page) == ["responding", "not_coming"]


def test_a_stand_down_still_counts_after_a_merge_is_undone(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    hub.answer(county)
    rig.at(30)
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    hub.answer(page, status="not_coming")
    rig.at(60)
    rig.cad.sources.unmerge_page(page, "Lt. Test")
    assert _both(hub, county, page) == ["not_coming"] * 2
    _anew(rig, hub, county)


def test_a_stand_down_still_counts_when_the_hub_attaches_the_page_elsewhere(tmp_path):
    """Nested in A, then attached by the hub to B: A keeps the stand-down and reads nothing else of B's."""
    rig, hub, page, a = _stood_down(tmp_path)
    b = _second_call(rig)
    rig.cad.sources._sweep_pages(b, [rig.cad.store.incident(page)], closed=False)
    assert rig.cad.store.incident(page)["status"] == "dismissed"
    hub.answer(b, "jordan")
    assert hub.listed(a) == [("Val", "not_coming")]
    assert sorted(hub.listed(b)) == [("Jordan", "responding"), ("Val", "not_coming")]
    _anew(rig, hub, a)


def test_a_stand_down_on_the_call_still_counts_on_the_card_that_leaves(tmp_path):
    """The other way round: responding on the page's card, then not coming on the call. It adds nobody to the card."""
    rig, hub, page, a = _nested(tmp_path)
    hub.answer(page)
    rig.at(60)
    hub.answer(a, status="not_coming")
    hub.answer(a, "casey", "not_coming")                     # never answered the page's card
    b = _second_call(rig)
    rig.at(70)
    rig.cad.sources.merge_page(page, b, "Lt. Test")
    assert hub.listed(b) == [("Val", "not_coming")]
    assert sorted(hub.listed(a)) == [("Casey", "not_coming"), ("Val", "not_coming")]


@pytest.mark.parametrize("on_the_card", [True, False], ids=["also answered on the card", "only on the two calls"])
@pytest.mark.parametrize("how", ["merged by a person", "attached by the hub"])
def test_an_old_calls_stand_down_never_replaces_an_answer_given_on_the_new_call(tmp_path, how, on_the_card):
    """Nested in A, with B open beside it. Coming to B, not coming to A: the page then goes to B."""
    rig, hub, page, a = _nested(tmp_path)
    hub.r.settle()
    with mock.patch.object(rig.cad.sources, "settle_nested"), mock.patch.object(rig.cad.sources, "_recheck_safe"):
        b = _second_call(rig)
    hub.answer(b, status="arrived")
    rig.at(60)
    if on_the_card:
        hub.answer(page)
    rig.at(70)
    hub.answer(a, status="not_coming")
    assert card_of(rig, page)["into"] == a
    rig.at(80)
    if how == "merged by a person":
        rig.cad.sources.merge_page(page, b, "Lt. Test")
    else:
        rig.cad.sources._sweep_pages(b, [rig.cad.store.incident(page)], closed=False)
    assert rig.cad.store.incident(page)["status"] == "dismissed"
    assert hub.listed(b) == [("Val", "arrived")] and hub.listed(page) == [("Val", "arrived")]
    assert hub.listed(a) == [("Val", "not_coming")]


# -- what settle() costs ------------------------------------------------------------------------------------------------


def _copies(rig, iid: int, rows: list[dict]) -> list[int]:
    """Incidents like this one, each with these columns changed."""
    like = rig.cad.store.one("SELECT * FROM incidents WHERE id = ?", (iid,))
    del like["id"]
    out = []
    with rig.cad.store.tx() as db:
        for change in rows:
            row = {**like, **change}
            row.update({k: f"{row[k]}-{len(out)}-{change['source_ref']}" for k in ("number",) if row.get(k)})
            out.append(db.execute(f"INSERT INTO incidents ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                                  list(row.values())).lastrowid)
    return out


def _old_calls(rig, county: int, start: int, n: int) -> None:
    ids = _copies(rig, county, [{"source_ref": f"feed:county:old{k}", "created_at": T0 - 30 * 86400, "status": "closed"}
                                for k in range(start, start + n)])
    with rig.cad.store.tx() as db:
        db.executemany("INSERT INTO source_reports (source, ref, rank, label, incident_id, first_seen, updated_at, data) "
                       "VALUES ('county', ?, 1, 'CAD', ?, 0, 0, '{}')", [(f"old{start + k}", i) for k, i in enumerate(ids)])


def test_settle_costs_no_more_with_years_of_old_calls(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    cards = _copies(rig, page, [{"source_ref": f"monitor:c{k}", "status": "dismissed", "closed_at": T0 + 30}
                                for k in range(5)])
    with rig.cad.store.tx() as db:
        db.executemany("INSERT INTO source_reports (source, ref, rank, label, incident_id, first_seen, updated_at, data) "
                       "VALUES ('paging', ?, 1000, 'Paging', ?, 0, 0, '{}')", [(f"c{k}", county) for k in range(5)])
    hub.r.settle()                                            # the pairs written once; then what every change costs
    assert set(cards) <= set(hub.r.calls.family(county)[1])

    def settle() -> list[tuple]:
        asked, q = [], rig.cad.store.q
        with mock.patch.object(rig.cad.store, "q", lambda sql, args=(): asked.append((sql, args)) or q(sql, args)):
            hub.r.settle()
        return asked

    _old_calls(rig, county, 0, 20)
    few = settle()
    _old_calls(rig, county, 20, 400)
    many = settle()
    assert len(many) == len(few) > 0
    for sql, args in many:                                    # and none of them reads through the old ones
        plan = [r["detail"] for r in rig.cad.store.q(f"EXPLAIN QUERY PLAN {sql}", args)]
        assert not [x for x in plan if re.match(r"SCAN (i|r|incidents|source_reports)\b", x)], (sql, plan)
