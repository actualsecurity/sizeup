"""Automatic answers and withdrawing one (#1334, sizeup/responders.py, docs/mobile-api.md section 10.3): an answer by hand
always wins, over the linked cards of one call, and an older version shows nothing withdrawn. Invented people and places."""
from __future__ import annotations

import pytest

from sizeup import responders as R
from sizeup.api.v1.switches import Switches
from sizeup.config import ConfigError, load
from tests.test_responders import Hub, _nested, _taken_out, _two_cards
from tests.test_page_nest import streets  # noqa: F401 - the made-up street map
from tests.test_api_v1_responders import Api, answer, fits, JORDAN, VAL


def say(hub, iid, status="responding", who="val", auto=False, seq=None, age=0, phone="p1", on=True):
    body = {"status": status, "seq": hub.nxt(seq), "age_s": age}
    if status in ("responding", "arrived"):
        body["to"] = "station"
    if auto:
        body["auto"] = True
    return hub.r.set_response(hub.id[who], phone, iid, body, on)


def mine(hub, iid, who="val"):
    x = hub.r.responders(iid, hub.id[who], "p1", True)["mine"]
    return None if x is None else (x["status"], x.get("auto", False))


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def test_an_automatic_answer_counts_like_any_and_only_the_person_is_told(hub):
    iid = hub.call()
    out = say(hub, iid, auto=True)
    assert out["result"] == "applied" and out["current"]["auto"] is True and mine(hub, iid) == ("responding", True)
    got = hub.r.responders(iid, hub.id["val"], "p1", True)
    assert "auto" not in got["items"][0] and got["counts"]["to_station"] == 1
    assert "auto" not in hub.r.glance([iid])[iid]["items"][0]
    assert "auto" not in hub.r.responders(iid, hub.id["val"], "p1")["mine"]                        # the feature off


def test_an_automation_never_replaces_a_hand_and_a_hand_always_replaces_it(hub, monkeypatch):
    monkeypatch.setattr(R, "AUTO_OPEN_S", 10 * R.RESPONDING_S)      # (the age rule has its own tests)
    iid = hub.call()
    say(hub, iid, "not_coming")
    out = say(hub, iid, auto=True)
    assert out["result"] == "superseded" and out["current"]["status"] == "not_coming"
    hub.clock.t += R.RESPONDING_S * 2
    other = hub.call(2)
    say(hub, other)
    hub.clock.t += R.RESPONDING_S + 1                                       # expired: still given by hand
    out = say(hub, other, auto=True)
    assert out["result"] == "superseded" and out["current"] is None
    third = hub.call(3)
    say(hub, third, auto=True, seq=50)
    hub.clock.t += 100
    out = say(hub, third, "not_coming", seq=2, age=600, phone="p1")          # a lower seq, tapped before the automatic one
    assert out["result"] == "applied" and mine(hub, third) == ("not_coming", False)


def test_a_hand_answer_that_waited_on_the_phone_wins_on_the_other_of_two_joined_cards(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    rig.at(100)
    say(hub, county, auto=True, seq=2)
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    out = say(hub, page, "not_coming", seq=1, age=70)                        # tapped first, on the page's card
    assert out["result"] == "applied" and out["current"]["status"] == "not_coming"
    for card in (page, county):
        assert hub.listed(card) == [("Val", "not_coming")] and mine(hub, card) == ("not_coming", False)
    assert say(hub, county, auto=True, seq=3)["result"] == "superseded"


def test_joined_later_the_hand_answer_is_shown_however_late_the_automatic_tap(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    say(hub, page, "not_coming")
    rig.at(100)
    say(hub, county, auto=True)
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    assert hub.listed(page) == hub.listed(county) == [("Val", "not_coming")]


def test_withdrawn_is_not_an_answer_and_no_automatic_one_follows(hub):
    iid = hub.call()
    say(hub, iid, auto=True, seq=9)
    out = say(hub, iid, "withdrawn", seq=1)                                  # a counter that started over
    assert out["result"] == "applied" and out["current"] is None and mine(hub, iid) is None
    assert hub.listed(iid) == [] and hub.r.glance([iid]) == {}
    assert hub.r.responders(iid, hub.id["val"], "p1")["counts"]["not_coming"] == 0
    assert say(hub, iid, "withdrawn", seq=1)["result"] == "unchanged"
    assert say(hub, iid, auto=True)["result"] == "superseded" and mine(hub, iid) is None
    assert say(hub, iid)["result"] == "applied" and mine(hub, iid) == ("responding", False)
    out = say(hub, iid, "withdrawn")
    assert out["result"] == "superseded" and out["current"]["status"] == "responding"


def test_an_undo_that_arrives_first_still_holds_and_holds_for_both_joined_cards(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    assert say(hub, county, "withdrawn")["result"] == "applied"
    assert say(hub, county, auto=True)["result"] == "superseded"
    say(hub, page, "responding", who="casey", auto=True)
    say(hub, county, "withdrawn", who="casey")
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    assert hub.listed(page) == hub.listed(county) == []                      # casey's was on the other card
    assert say(hub, page, auto=True)["result"] == "superseded"


def test_a_closed_call_takes_no_new_withdrawal_but_answers_a_retry(hub):
    iid = hub.call()
    say(hub, iid, auto=True)
    say(hub, iid, "withdrawn", seq=7)
    hub.set_status(iid, "closed")
    assert say(hub, iid, "withdrawn", seq=7)["result"] == "unchanged"
    with pytest.raises(R.CallClosed):
        say(hub, iid, "withdrawn", seq=8)


def test_off_nothing_automatic_is_taken_and_what_was_withdrawn_stays_gone(hub):
    iid = hub.call()
    say(hub, iid, auto=True)
    say(hub, iid, "withdrawn")
    for kw in ({"auto": True}, {"status": "withdrawn"}):
        with pytest.raises(R.Invalid):
            say(hub, iid, on=False, **kw)
    assert hub.listed(iid) == []
    other = hub.call(2)
    say(hub, other, auto=True)
    assert say(hub, other, "not_coming", on=False)["result"] == "applied"    # a hand still wins


@pytest.mark.parametrize("body", [{"status": "responding", "to": "station", "auto": "yes"},
                                  {"status": "withdrawn", "auto": True}, {"status": "withdrawn", "to": "station"}])
def test_bodies_refused(hub, body):
    iid = hub.call()
    with pytest.raises(R.Invalid):
        hub.r.set_response(hub.id["val"], "p1", iid, {"seq": 1, "age_s": 0, **body}, True)


def test_what_an_older_version_reads_never_shows_a_withdrawn_answer(hub):
    """It reads the applied rows of "call:" things and counts them by status, failing on one it does not know."""
    iid = hub.call()
    say(hub, iid, auto=True)
    say(hub, iid, "withdrawn")
    rows = hub.mdb.db.execute("SELECT thing, applied, body FROM responder_changes").fetchall()
    assert not [r for r in rows if r[0].startswith("call:") and r[1]]
    assert not [r for r in rows if r[0].startswith("call:") and "withdrawn" in r[2]]


def test_the_routes_take_it_only_with_the_feature(tmp_path):
    api = Api(tmp_path)
    iid = api.hub.call()
    path = f"/api/v1/me/incidents/{iid}/response"
    status, got, _ = api.call("PUT", path, body=answer(auto=True))
    assert status == 400 and got["error"]["code"] == "bad_request"
    api.v1.switches = Switches(lambda: True, lambda: {"responders": True, "auto_answers": True})
    status, got, _ = api.call("PUT", path, body=answer(auto=True))
    assert status == 200 and got["current"]["auto"] is True
    fits("ResponseResult", got)
    got = api.call("GET", f"/api/v1/incidents/{iid}/responders", VAL)[1]
    assert got["mine"]["auto"] is True and "auto" not in got["items"][0]
    fits("ResponseList", got)
    assert api.call("GET", f"/api/v1/incidents/{iid}/responders", JORDAN)[1]["mine"] is None
    got = api.call("PUT", path, body={"status": "withdrawn", "seq": 2, "age_s": 0})[1]
    assert got["result"] == "applied" and got["current"] is None
    fits("ResponseResult", got)


def test_it_needs_responders(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text('[cloud]\nrole = "hub"\n\n[mobile]\nenabled = true\nfeatures = ["auth", "auto_answers"]\n')
    with pytest.raises(ConfigError, match='needs "responders"'):
        load(f)


@pytest.mark.parametrize("status", ["responding", "not_coming"])
def test_an_undo_after_a_separate_leaves_the_other_calls_answer(tmp_path, status):
    rig, hub, page, county = _nested(tmp_path)
    hub.r.settle()
    rig.cad.sources.separate_page(page, "Lt. Test")
    rig.at(100)
    say(hub, county, status, auto=True)
    assert say(hub, page, "withdrawn")["result"] == "applied"
    assert hub.listed(county) == [("Val", status)] and hub.listed(page) == []


@pytest.mark.parametrize("status", ["responding", "not_coming"])
@pytest.mark.parametrize("undo", ["page", "county"])
def test_an_answer_given_while_joined_then_separated_is_undone_on_one_card_only(tmp_path, status, undo):
    rig, hub, page, county = _nested(tmp_path)
    say(hub, county, status, auto=True)
    rig.at(100)
    rig.cad.sources.separate_page(page, "Lt. Test")
    here, there = (page, county) if undo == "page" else (county, page)
    before = hub.listed(there)
    assert say(hub, here, "withdrawn")["result"] == "applied"
    assert hub.listed(here) == [] and hub.listed(there) == before


def test_an_undo_leaves_what_was_answered_on_a_card_after_it_was_taken_out(tmp_path):
    rig, hub, page, county = _nested(tmp_path)
    hub.r.settle()
    _taken_out(rig, page, county, "maybe_other")
    rig.at(100)
    say(hub, county, auto=True)
    assert say(hub, page, "withdrawn")["result"] == "applied"
    assert hub.listed(county) == [("Val", "responding")] and hub.listed(page) == []


def refused(hub, iid, status="responding", **kw):
    with pytest.raises(R.AutoRefused) as e:
        say(hub, iid, status, auto=True, **kw)
    return str(e.value)


def test_an_automation_is_refused_for_an_old_call_and_nothing_is_changed(hub):
    iid = hub.call()
    say(hub, iid, auto=True, seq=1)
    hub.clock.t += R.AUTO_OPEN_S + 1
    assert "30 minutes" in refused(hub, iid, "not_coming", seq=2)
    assert mine(hub, iid) == ("responding", True)
    assert say(hub, iid, auto=True, seq=1, age=R.AUTO_OPEN_S + 1)["result"] == "unchanged"        # a retry
    assert say(hub, iid, "not_coming", seq=3)["result"] == "applied"                              # by hand: as ever
    assert say(hub, iid, "withdrawn", seq=4)["result"] == "superseded"


def test_an_automatic_arrival_follows_an_automatic_coming_however_old_the_call(hub):
    iid, other = hub.call(1), hub.call(2)
    say(hub, iid, auto=True)
    hub.clock.t += R.AUTO_OPEN_S + 1
    assert say(hub, iid, "arrived", auto=True)["result"] == "applied" and mine(hub, iid) == ("arrived", True)
    assert "30 minutes" in refused(hub, other, "arrived")                                         # no first answer


def test_an_automation_is_refused_for_a_notice_and_for_a_call_not_ours(hub, monkeypatch):
    iid = hub.call(1)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET emergency = 0 WHERE id = ?", (iid,))
    assert "not one of our calls" in refused(hub, iid)
    assert say(hub, iid)["result"] == "applied"
    other = hub.call(2)
    monkeypatch.setattr(hub.cad.store, "notice", lambda i: i == other)
    assert "a notice" in refused(hub, other)


def test_after_a_merge_the_age_is_that_of_the_call_it_counts_on(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    rig.at(R.AUTO_OPEN_S - 10)
    later = hub.call(9)
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    rig.at(R.AUTO_OPEN_S + 100)
    assert "30 minutes" in refused(hub, page)
    assert say(hub, later, auto=True)["result"] == "applied"
