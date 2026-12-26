"""Acknowledging a notice (#1349) over the real handler: kept once, never an answer, served with the call. Invented
people and streets."""
from __future__ import annotations

import time

import pytest

from tests import test_api_v1_change_kinds as change_kinds
from tests.test_api_v1_change_kinds import hub, phones  # noqa: F401 (hub: the fixture, a real server)
from tests.test_api_v1_responders import JORDAN, VAL, Api, fits
from tests.test_page_nest import streets  # noqa: F401 (the autouse fixture the nested scene needs)
from tests.test_responders import _nested, _taken_out


@pytest.fixture
def api(tmp_path):
    return Api(tmp_path)


def make(api, typ="NOTIF"):
    return api.cad.create({"type": typ, "address": "200 Example Ave", "operator": "Lt. Test"})["id"]


def ack(api, iid, who=VAL, seq=1, age=0):
    status, got, _ = api.call("PUT", f"/api/v1/me/incidents/{iid}/acknowledgement", who, {"seq": seq, "age_s": age})
    return status, got


def refused(got):
    return got["error"]["code"]


def who_has(api, iid):
    return [(x["person"]["name"], x["at"]) for x in api.service.responders.acknowledged([iid]).get(iid, [])]


def test_it_is_kept_once_with_the_first_tap(api):
    iid = make(api)
    status, got = ack(api, iid, age=20)
    assert status == 200 and got["result"] == "applied" and got["last_seq"] == 1
    fits("AcknowledgementResult", got)
    again = ack(api, iid, age=25)[1]                                      # the same press, sent again
    second = ack(api, iid, seq=2)[1]                                      # pressed again
    assert again["result"] == second["result"] == "unchanged" and second["at"] == got["at"]
    ack(api, iid, JORDAN)
    assert [n for n, _ in who_has(api, iid)] == ["Val", "Jordan"]


def test_the_earliest_tap_counts_and_one_over_a_day_old_is_refused(api):
    iid = make(api)
    first = ack(api, iid, age=10)[1]["at"]
    earlier = ack(api, iid, seq=2, age=500)[1]                            # another phone's earlier press, arriving later
    assert earlier["result"] == "unchanged" and earlier["at"] < first and who_has(api, iid)[0][1] == earlier["at"]
    assert ack(api, make(api), seq=3, age=86401)[0] == 400


def test_an_ordinary_answer_on_a_notice_is_still_taken_and_acknowledges_nothing(api):
    iid = make(api)
    status = api.call("PUT", f"/api/v1/me/incidents/{iid}/response",
                      body={"status": "responding", "to": "station", "seq": 1, "age_s": 0})[0]
    assert status == 200 and who_has(api, iid) == []
    assert api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]["counts"]["to_station"] == 1


def test_it_is_never_an_answer(api):
    iid = make(api)
    ack(api, iid)
    got = api.call("GET", f"/api/v1/incidents/{iid}/responders")[1]
    assert got["items"] == [] and got["mine"] is None and sum(got["counts"].values()) == 0
    assert not api.service.responders.answered() and api.service.console()["calls"] == {}


def test_refused_on_what_is_no_notice_or_closed_and_a_retry_still_stands(api):
    call, notice, other = make(api, "STRU"), make(api), make(api)
    assert (ack(api, call)[0], refused(ack(api, call)[1])) == (409, "not_notice")
    assert ack(api, 999999)[0] == 404
    assert ack(api, notice)[0] == 200
    for iid in (notice, other):
        api.cad.close(iid, {"operator": "Lt. Test", "disposition": "COMPLETE"})
    status, got = ack(api, other, seq=2)
    assert (status, refused(got)) == (409, "call_closed")
    assert ack(api, notice)[1]["result"] == "unchanged"                   # recorded before it closed
    assert api.call("PUT", f"/api/v1/me/incidents/{notice}/acknowledgement", body={"seq": 1})[0] == 400


def test_the_call_says_who_and_the_person_finds_themself(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(change_kinds, "KINDS", ("incident",))
    a, b = phones(hub)
    iid = str(hub.app.cad.create({"type": "NOTIF", "address": "12 Example St", "operator": "Lt. Ruiz"})["id"])
    b.hears("incident", iid)
    before = b.get(f"/api/v1/incidents/{iid}")
    assert before["notice"] is True and "acknowledged" not in before
    time.sleep(1.1)
    a.put(f"/api/v1/me/incidents/{iid}/acknowledgement", {"seq": 1, "age_s": 0})
    assert b.hears("incident", iid) < 3.0                                 # no CAD write, still announced
    after = b.get(f"/api/v1/incidents/{iid}")
    listed = next(i for i in b.get("/api/v1/incidents")["items"] if i["id"] == iid)
    me = a.get("/api/v1/me")["person_id"]
    assert [x["person"]["id"] for x in after["acknowledged"]] == [me] == [x["person"]["id"] for x in listed["acknowledged"]]
    assert after["rev"] != before["rev"] and b.get("/api/v1/me")["person_id"] != me


@pytest.mark.parametrize("tapped_on", ["page", "county"])
def test_one_tapped_after_a_page_was_taken_out_stays_on_its_own_card(tmp_path, tapped_on):
    rig, hub, page, county = _nested(tmp_path)
    other = county if tapped_on == "page" else page

    def tap(iid, who):
        return hub.r.acknowledge(hub.id[who], "p1", iid, {"seq": hub.nxt(None), "age_s": 0}, True)

    def names(iid):
        return sorted(x["person"]["name"] for x in hub.r.acknowledged([iid]).get(iid, []))
    tap(county, "val")                                                     # while the two were one
    _taken_out(rig, page, county, "maybe_other")
    rig.at(100)
    mine = page if tapped_on == "page" else county
    tap(mine, "casey")
    assert names(mine) == ["Casey", "Val"] and names(other) == ["Val"]
    assert tap(other, "casey")["result"] == "applied"                      # not "unchanged" for the other card's tap
    assert names(other) == ["Casey", "Val"]
