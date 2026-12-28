"""The app's pre-alerts (#1461, sizeup/api/v1/prealerts.py): the snapshot's list, one pre-alert's detail, who sees which,
the change stream, and what a read costs. Over pre-alerts raised by the hub's own watches (test_prealert_info.py's HPN
ATC and radio intel, test_airport_watch.py's alert level). Everything is invented."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from sizeup import context_bundle
from sizeup.api.v1.changelog import ACCESS, PREALERT_GAP_S, PrealertsFollow, reads_visible
from sizeup.api.v1 import prealerts
from sizeup.api.v1.rev import rev_of
from sizeup.atc import AtcWatch
from sizeup.cad.airport_alerts import AirportAlert, told
from sizeup.cad.sources import PROMOTE_S, REPORT_STALE_S
from sizeup.intel import airrows
from sizeup.intel.airport import AirportContext
from tests import openapi_spec as oas
from tests.test_airport_watch import DECLARE, World
from tests.test_api_v1_auth import RIVA
from tests.test_api_v1_change_kinds import Phone, Real
from tests.test_api_v1_reads import DOC, conforms, get, v1_for
from tests.test_api_v1_responders_spec import errors, load
from tests.test_intel import FakeNotifier
from tests.test_prealert_info import airport, intel  # noqa: F401 - fixtures
from tests.test_roles import people

SMOKE = "Westchester tower, JetBlue 1234, we see what looks like a brush fire off the departure end, maybe a mile"


@pytest.fixture
def tower(airport):  # noqa: F811
    cad, say, _clock, _kept = airport
    cad.channel_record = lambda label: True
    say.watch = next(c.cell_contents for c in say.__closure__ if isinstance(c.cell_contents, AtcWatch))
    return airport


@pytest.fixture
def level():
    """60 Control's alert level 1, declared on the fire radio (its words kept in the radio log, as the hub's are)."""
    w = World()
    people(w.cad)
    w.cad.has_clip = lambda cid: True
    w.cad.source_rows = lambda: [{"source": "p25:westchester:307", "record": True}]

    def radio(at, text):
        """A transmission on the fire channel, as the radio log takes it in: the CAD hands it to the watch itself."""
        w.n += 1
        t = w.at(at)
        w.cad.comms.record({"id": f"r{w.n}", "source": "Fire/EMS 15", "talkgroup": 307, "start": t, "end": t + 3,
                            "text": text, "status": "done", "model": "whisper"})
        rows = w.alerts._rows("1 = 1", (), 1)
        return rows[0] if rows else None
    w.radio = radio
    return w


def listed(cad, who="val"):
    status, body, _ = get(v1_for(cad), "/api/v1/snapshot", who=who)
    assert status == 200
    conforms(body, "GET", "/api/v1/snapshot")
    return body["prealerts"]


def one(cad, pid, who="val"):
    status, body, _ = get(v1_for(cad), f"/api/v1/prealerts/{pid}", who=who)
    if status != 200:
        assert status == 404 and body["error"]["code"] == "not_found"
        return None
    conforms(body, "GET", "/api/v1/prealerts/{id}")
    return body


def parts_of(schema) -> list[dict]:
    return [schema, *schema.get("allOf", [])]


def fields(schema) -> tuple[set, set]:
    """(every field of a schema, the required ones), its allOf included."""
    parts = parts_of(schema)
    return ({k for p in parts for k in p.get("properties", {})}, {k for p in parts for k in p.get("required", [])})


# -- the spec ---------------------------------------------------------------------------------------------------------

def test_the_spec_is_valid_and_its_examples_fit():
    validate(oas.spec())
    for name in ("Prealert", "PrealertDetail"):
        assert not errors(load(f"schemas/{name}.yaml"), load(f"examples/{name}.yaml")), name
    snap = load("schemas/Snapshot.yaml")
    assert "prealerts" not in snap["required"] and snap["properties"]["prealerts"]["maxItems"] == prealerts.LIST_MAX
    assert "prealert" in load("schemas/Change.yaml")["properties"]["kind"]["enum"]


def test_no_new_word_is_an_enum_and_the_aircrafts_position_can_come_later():
    for name in ("Prealert", "PrealertDetail", "PrealertPlace", "PrealertAircraft"):
        assert "enum" not in json.dumps([x.get("properties") for x in parts_of(load(f"schemas/{name}.yaml"))]), name
    schema = load("schemas/PrealertDetail.yaml")
    assert "aircraft" not in fields(schema)[0]
    assert not errors(schema, {**load("examples/PrealertDetail.yaml"), "aircraft": {"lat": 41.0, "lon": -73.7, "at": 1.0}})


def test_how_one_ended_is_the_consoles_own_code_and_words(level, intel, monkeypatch):  # noqa: F811
    """context_bundle.ended (#1462) reads the stored row, for both kinds: no rule and no word of this module's."""
    w, (cad, ev, _old) = level, intel
    a, was, asked = w.radio(20, DECLARE), context_bundle.ended, []
    monkeypatch.setattr(context_bundle, "ended", lambda r: (asked.append(r), was(r))[1])
    w.alerts.dismiss(a["id"], {"operator": "Lt. Example", "reason": "a drill"})
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET status = 'ended', category = 'squawk', note = 'Ended: no longer reported'")
    cad.clock.t += 5
    [one_], [two] = listed(w.cad), listed(cad, "casey")
    assert (one_["end_code"], one_["end_text"]) == ("dismissed", context_bundle.ENDED["dismissed"])
    assert (two["end_code"], two["end_text"]) == ("lost", context_bundle.ENDED["lost"])          # (never "cleared")
    assert {"status", "note"} <= set(asked[0]) and "pack" not in asked[0]
    assert {"pack", "category", "status", "note", "updated_at"} <= set(asked[-1])
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET category = 'shots', note = ''")
    cad.clock.t += 5
    assert listed(cad, "casey")[0]["end_text"] == "Called off"


# -- an airport alert, start to end -------------------------------------------------------------------------------------

def test_an_alert_level_is_listed_with_what_it_is_about_and_how_it_ended(level):
    w = level
    a = w.radio(20, DECLARE)
    [row] = listed(w.cad)
    assert row == {"id": f"aircraft:{a['id']}", "source": "airport", "kind": "alert_level", "source_name": "60 Control",
                   "title": "HPN Alert 1 · standby", "about": "Citation · flaps · 5 mi final RWY 16 · Probable N123AB (C68A)",
                   "at": a["at"], "status": "open", "incident_id": None, "rev": row["rev"]}
    assert row["rev"] == rev_of({k: v for k, v in row.items() if k != "rev"})
    kept = w.alerts.get(a["id"])["data"]["aircraft"][0]                     # the only one that fits (#1463), and a pick
    said = [prealerts._aircraft({**kept, **more})["match"] for more in ({}, {"found": "pick", "status": "identified"})]
    assert said == ["Probable: no callsign heard", "Picked by a person"]
    w.radio(300, "Engine 99 to 60 Control, we are staged at the gate")
    d = one(w.cad, row["id"])
    assert [(t["text"][:12], t["evidence"], t["has_audio"]) for t in d["transmissions"]] \
        == [("60 Control, ", True, True), ("Engine 99 to", False, True)]
    assert d["radio_open"] is True
    assert d["following"] == {"channel": d["transmissions"][0]["channel"],
                              "channel_key": d["transmissions"][0]["channel_key"], "since": a["at"]}
    assert {f["label"] for f in d["facts"]} == {"Alert"}
    w.radio(600, "60 Control, car 9901, the aircraft is safely on the ground")
    [row] = listed(w.cad)
    end = context_bundle.ended(w.alerts.get(a["id"]))
    assert (row["status"], row["end_code"], row["end_text"], row["ended_at"]) \
        == ("ended", end["code"], end["words"], w.clock())
    d = one(w.cad, row["id"])
    assert d["end_text"] == row["end_text"]
    assert [t["evidence"] for t in d["transmissions"]] == [True, False, True]


def test_a_call_that_comes_takes_it_over_and_it_leaves_the_list_a_day_after_it_ended(level):
    w = level
    a = w.radio(20, "60 Control, car 9901, declaring an alert level 2 for a Citation, runway 34")
    [inc] = w.incidents()
    [row] = listed(w.cad)
    assert row["incident_id"] == str(inc["id"]) and row["status"] == "open"
    w.alerts.dismiss(a["id"], {"operator": "Lt. Example", "reason": "a drill, says Sam"})
    w.at(20 + prealerts.RECENT_S - 5)
    [row] = listed(w.cad)
    assert row["end_text"] == "Dismissed"
    assert "Example" not in json.dumps([row, one(w.cad, row["id"])]) and "Sam" not in json.dumps(one(w.cad, row["id"]))
    w.at(20 + prealerts.RECENT_S + 5)
    assert listed(w.cad) == []
    assert one(w.cad, row["id"])["status"] == "dismissed"                  # (its alert still opens it)


# -- nobody sent yet, how sure, and an airport call that came in around it --------------------------------------------

def airport_call(cad, at, status="active", **kw):
    """An airport call from anywhere (60 Control's, a page's, a person's), tied to no pre-alert."""
    f = {"type": "AIRPORT", "address": "240 Airport Rd", "lat": 41.0688, "lon": -73.7043, **kw}
    iid = cad.store.create_incident(**f, status="queued")
    become(cad, iid, status, created_at=at)
    return iid


def become(cad, iid, status, **kw):
    with cad.store.tx() as db:
        for k, v in {"status": status, **kw}.items():
            db.execute(f"UPDATE incidents SET {k} = ? WHERE id = ?", (v, iid))


def county(cad, state="ok"):
    """The county's feed says how it is, as the station reports it."""
    cad.sources.on_health({"source": "county", "label": "County feed", "rank": 1, "state": state, "reason": "", "at": cad.clock()})


def test_it_says_that_nobody_is_sent_and_how_sure_it_is_as_ntfy_does(tower):
    cad, say, _clock, _kept = tower
    a = cad.airport_alerts.get(say(1, SMOKE, 0)["id"])
    county(cad)
    d = one(cad, f"aircraft:{a['id']}")
    assert d["dispatched"] is False and listed(cad)[0]["dispatched"] is False
    assert told(a)["confidence"] == f"alert {d['confidence']} {d['confidence_percent']}%"
    cad.airport_alerts.dismiss(a["id"], {"operator": "Lt. Example"})
    assert "dispatched" not in one(cad, f"aircraft:{a['id']}")


def test_radio_intel_says_its_level_as_ntfy_does(intel):  # noqa: F811
    cad, ev, _old = intel
    d = one(cad, f"radio:{ev.id}", "casey")
    assert d["confidence"] == ev.level and "confidence_percent" not in d and "dispatched" not in d


def test_its_own_call_queued_is_not_dispatched_and_active_is(level):
    w = level
    w.radio(20, "60 Control, car 9901, declaring an alert level 2 for a Citation, runway 34")
    county(w.cad)
    [inc], [row] = w.incidents(), listed(w.cad)
    assert inc["status"] == "queued" and row["incident_id"] == str(inc["id"]) and row["dispatched"] is False
    become(w.cad, inc["id"], "active")
    [row] = listed(w.cad)
    assert row["dispatched"] is True and "near_incident_id" not in row


def test_an_airport_call_dispatched_while_a_tower_alert_is_open_is_named_and_nothing_is_linked(tower):
    cad, say, clock, _kept = tower
    a = say(1, SMOKE, 0)
    county(cad)
    _f, look, _said = follower(cad)
    look()
    clock.t += 1
    before = cad.airport_alerts.get(a["id"])
    iid = airport_call(cad, clock())
    assert list(look()) == [f"aircraft:{a['id']}"]                        # (at once, not after the 5 s of words)
    [row] = listed(cad)
    assert (row["near_incident_id"], row["incident_id"], row["status"]) == (str(iid), None, "open")
    assert "dispatched" not in row and one(cad, row["id"])["near_incident_id"] == str(iid)
    assert cad.airport_alerts.get(a["id"]) == before                      # the alert is as it was
    become(cad, iid, "closed")
    [row] = listed(cad)
    assert "near_incident_id" not in row and "dispatched" not in row      # (somebody was sent, and is back)


@pytest.mark.parametrize("after,kw", (
    (-6 * 60, {}), (-21 * 60, {"subtype": "ALERT-2"}), (21 * 60, {}),      # another time
    (60, {"lat": 41.0, "lon": -73.66}),                                    # off the airport
    (60, {"status": "queued"}), (60, {"type": "STRU"}),                     # not run, not an airport call
    (60, {"acft_type": "Cessna"})))                                        # another aircraft (it is an Airbus)
def test_a_call_that_is_not_its_own_is_not_named(tower, after, kw):
    cad, say, clock, _kept = tower
    a = say(1, SMOKE, 0)
    cad.airport_alerts.update_id(a["id"], data={"aircraft": [{"callsign": "JBU1234", "type": "A320"}]})
    airport_call(cad, a["at"] + after, **kw)
    assert "near_incident_id" not in listed(cad)[0]


def test_an_aircraft_that_is_only_a_guess_rules_no_call_out(tower):
    cad, say, clock, _kept = tower
    a = say(1, SMOKE, 0)
    iid = airport_call(cad, a["at"] + 60, acft_type="Cessna")
    guess = {"callsign": "JBU1234", "type": "A320", "status": "probable"}
    for plane, near in ((guess, str(iid)), ({**guess, "picked": True}, None), ({**guess, "status": "identified"}, None)):
        cad.airport_alerts.update_id(a["id"], data={"aircraft": [plane]})
        assert listed(cad)[0].get("near_incident_id") == near, plane


def test_an_alert_already_called_in_is_named_and_two_that_fit_are_not(tower):
    cad, say, clock, _kept = tower
    a = say(1, SMOKE, 0)
    iid = airport_call(cad, a["at"] - 15 * 60, subtype="ALERT-2")
    assert listed(cad)[0]["near_incident_id"] == str(iid)
    airport_call(cad, a["at"] + 60)
    row = listed(cad)[0]
    assert "near_incident_id" not in row and "dispatched" not in row


def test_nobody_sent_is_said_only_while_the_countys_calls_are_read(tower):
    """No feed, one failing, one silent, a restart: not known, so nothing is said of it."""
    cad, say, clock, _kept = tower
    a = say(1, SMOKE, 0)
    said = lambda: listed(cad)[0].get("dispatched", "not known")  # noqa: E731
    assert said() == "not known"                                         # no feed has reported (paging alone is not enough)
    county(cad)
    assert said() is False
    f, look, _said = follower(cad)
    look()
    assert f.due == clock() + REPORT_STALE_S                             # (looked at again when its word is too old)
    clock.t += 5
    county(cad, "backing_off")                                           # at once, though the console waits to show it
    assert list(look()) == [f"aircraft:{a['id']}"] and said() == "not known"
    clock.t += 5
    county(cad)
    assert said() is False
    clock.t += REPORT_STALE_S + 1
    assert said() == "not known"                                         # silent
    county(cad)
    assert said() == "not known"                                         # only just back
    clock.t += PROMOTE_S
    county(cad)
    assert said() is False
    clock.t += 1
    cad.sources._started = clock()                                       # restarted: the report kept is the last run's
    assert said() == "not known"
    clock.t += 1
    county(cad)
    assert said() is False


@pytest.mark.parametrize("kw", (
    {"status": "queued"}, {"status": "pending"}, {"status": "closed"},   # a card nobody took yet is 60 Control's call too
    {"status": "queued", "type": "STRU"},                                # at the airport by its place
    {"status": "queued", "type": "", "lat": None, "lon": None}))         # nobody can say yet what or where it is
def test_nobody_sent_is_not_said_while_a_call_may_be_the_one(tower, kw):
    cad, say, _clock, _kept = tower
    a = say(1, SMOKE, 0)
    county(cad)
    assert listed(cad)[0]["dispatched"] is False
    airport_call(cad, a["at"] + 60, **kw)
    assert "dispatched" not in listed(cad)[0]


def test_its_own_queued_call_that_the_county_has_too_may_have_been_sent(level):
    w = level
    w.radio(20, "60 Control, car 9901, declaring an alert level 2 for a Citation, runway 34")
    [inc] = w.incidents()
    county(w.cad)
    assert listed(w.cad)[0]["dispatched"] is False
    w.cad.sources._put("county", "X1", 1, "County feed", w.clock(), {"units": []}, inc["id"])
    assert "dispatched" not in listed(w.cad)[0]


def test_its_own_call_whose_units_are_back_is_not_one_nobody_was_sent_to(level):
    w = level
    w.radio(20, "60 Control, car 9901, declaring an alert level 2 for a Citation, runway 34")
    [inc] = w.incidents()
    county(w.cad)
    unit = w.cad.store.q("SELECT id FROM units LIMIT 1")[0]["id"]
    with w.cad.store.tx() as db:                                       # as the store has it once they cleared
        db.execute("INSERT INTO assignments (incident_id, unit_id, dispatched_at, cleared_at) VALUES (?, ?, ?, ?)",
                   (inc["id"], unit, w.clock(), w.clock()))
    become(w.cad, inc["id"], "pending")
    [row] = listed(w.cad)
    assert row["status"] == "open" and "dispatched" not in row


def test_a_call_elsewhere_changes_nothing(tower):
    cad, say, _clock, _kept = tower
    a = say(1, SMOKE, 0)
    county(cad)
    airport_call(cad, a["at"] + 60, type="STRU", lat=41.0, lon=-73.66)
    row = listed(cad)[0]
    assert row["dispatched"] is False and "near_incident_id" not in row


def test_airport_calls_that_cannot_be_read_cost_only_what_they_say(tower, monkeypatch):
    cad, say, _clock, _kept = tower
    say(1, SMOKE, 0)
    county(cad)
    monkeypatch.setattr(cad.airport_alerts, "airport_calls", lambda now: 1 / 0)
    [row] = listed(cad)
    assert row["status"] == "open" and "dispatched" not in row


def test_a_call_keeps_an_open_one_once_closed_and_only_a_dismissed_one_gives_it_back(level):
    """The admin's words: above the calls until a call comes in."""
    w = level
    a = w.radio(20, "60 Control, car 9901, declaring an alert level 2 for a Citation, runway 34")
    iid = w.incidents()[0]["id"]
    into = w.cad.create({"type": "AIRPORT", "address": "100 Example Ave", "operator": "Lt. Example"})["id"]

    def tied(call, status, to=None):
        with w.cad.store.tx() as db:
            db.execute("UPDATE incidents SET status = ? WHERE id = ?", (status, call))
            if to:                                                    # (as Store.dismiss writes it for a folded card)
                db.execute("INSERT INTO incident_merges (incident_id, into_id, at) VALUES (?, ?, ?)", (call, to, w.clock()))
        assert w.alerts.get(a["id"])["status"] == "open"
        [row] = listed(w.cad)
        assert row["status"] == "open" and one(w.cad, row["id"])["incident_id"] == row["incident_id"]
        return row["incident_id"]
    assert listed(w.cad)[0]["incident_id"] == str(iid)
    assert tied(iid, "closed") == str(iid)                            # closed: stays taken over
    assert tied(iid, "active") == str(iid)                            # reopened: as before
    assert tied(iid, "dismissed") is None                             # never a real call: back on top
    assert tied(iid, "queued") == str(iid)
    assert tied(iid, "dismissed", to=into) == str(into)               # merged: the one it went into ...
    assert tied(into, "closed") == str(into)                          # ... closed too
    assert tied(into, "dismissed") is None                            # ... but not a dismissed one


def test_merges_in_a_ring_end(level):
    w = level
    a, b = (w.cad.create({"type": "MVA", "address": f"{n} Example Ave", "operator": "Lt. Example"})["id"] for n in (100, 200))
    with w.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'dismissed'")
        db.executemany("INSERT INTO incident_merges (incident_id, into_id, at) VALUES (?, ?, 1)", [(a, b), (b, a)])
    assert set(w.alerts.calls([a, b, 999])) == {a, b} and w.alerts.calls([]) == {}


def test_an_ads_b_emergencys_push_id_opens_it(level, monkeypatch):
    w = level
    a, _ = w.alerts.raise_alert(AirportAlert("adsb", "squawk", "a0b1c2", "ADS-B: 7700", alarm_id=7, push=False))
    [row] = listed(w.cad)
    assert row["alarm_id"] == "7" and one(w.cad, "aircraft:squawk-7")["id"] == row["id"] == f"aircraft:{a['id']}"
    assert one(w.cad, "aircraft:squawk-8") is None
    v1, built, was = v1_for(w.cad), [], prealerts.Prealerts.build
    monkeypatch.setattr(prealerts.Prealerts, "build", lambda self: (built.append(1), was(self))[1])
    for _ in range(20):
        assert get(v1, "/api/v1/prealerts/aircraft:squawk-7")[0] == 200
    assert len(built) == 1                                            # (the kept list, not one made for each)


def test_a_level_its_call_held_open_ends_when_it_did_and_not_when_it_was_last_heard(level):
    w = level
    a = w.radio(20, "60 Control, car 9901, declaring an alert level 2 for a Citation, runway 34")
    iid = w.incidents()[0]["id"]
    w.at(prealerts.RECENT_S + 7200)                                    # its call goes on for more than a day
    w.alerts.tick()
    assert listed(w.cad)[0]["status"] == "open"
    with w.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'closed', closed_at = ? WHERE id = ?", (w.clock(), iid))
    assert [r["status"] for r in listed(w.cad)] == ["open"]            # (until the hub has written its end down)
    w.alerts.tick()
    [row] = listed(w.cad)
    assert (row["status"], row["ended_at"]) == ("expired", w.clock()) and w.alerts.get(a["id"])["outcome_at"] == w.clock()


def test_one_just_dismissed_is_never_said_to_be_open(level):
    w = level
    a = w.radio(20, DECLARE)
    v1, path = v1_for(w.cad), f"/api/v1/prealerts/aircraft:{a['id']}"
    assert get(v1, path)[1]["status"] == "open"
    w.alerts.dismiss(a["id"], {"operator": "Lt. Example"})             # (the clock stands: within the second)
    d = get(v1, path)[1]
    assert (d["status"], d["end_text"]) == ("dismissed", "Dismissed")


def test_one_nobody_answers_runs_out_by_itself_and_a_read_writes_nothing(tower):
    cad, say, clock, kept = tower
    a = say(3, SMOKE, 5)
    before = cad.store.db.total_changes
    clock.t += cad.airport_alerts.expire_s + 60
    [row] = listed(cad)
    one(cad, row["id"])
    assert (row["status"], row["end_text"]) == ("expired", "Expired")
    assert cad.store.db.total_changes == before and cad.airport_alerts.get(a["id"])["status"] == "open"
    clock.t += 60
    cad.airport_alerts.tick()                              # the hub writes it down: nothing new for a phone
    [after] = listed(cad)
    assert after == row


def test_the_detail_says_the_aircraft_in_words_and_plays_only_what_can_be_played(tower):
    cad, say, clock, kept = tower
    say(2, "JetBlue 1234, runway one six, cleared for takeoff", -30)
    say(3, SMOKE, 5)
    a = say(4, "JetBlue 1234, thanks, we'll roll the trucks", 10)
    say(5, "November one two three alfa bravo, contact departure", 60)
    kept.update({"HPNTower-3", "HPNTower-5"})
    d = one(cad, f"aircraft:{a['id']}")
    assert d["source_name"] == "HPN ATC" and d["title"].startswith("HPN ATC: possible brush fire")
    assert [(t["id"], t["evidence"], t["has_audio"]) for t in d["transmissions"]] == [
        ("HPNTower-2", True, False), ("HPNTower-3", True, True), ("HPNTower-4", True, False), ("HPNTower-5", False, True)]
    [plane] = d["aircraft_words"]
    assert plane["callsign"] == "JBU1234" and plane["match"].startswith("ADS-B match")
    assert all(isinstance(v, str) for k, v in plane.items() if k != "as_of")
    assert not {"lat", "lon", "hex", "reg"} & set(plane) and "aircraft" not in d
    assert d["place"]["approximate"] is True
    assert get(v1_for(cad, media=True), "/api/v1/prealerts/aircraft%3A" + str(a["id"]))[0] == 200


def test_one_gone_from_the_radio_log_keeps_its_words_and_offers_no_audio(tower):
    cad, say, clock, kept = tower
    kept.add("HPNTower-1")
    a = say(1, "Westchester tower, November one two three alfa bravo, mayday mayday mayday, engine failure", 0, record=False)
    [t] = one(cad, f"aircraft:{a['id']}")["transmissions"]
    assert "mayday" in t["text"].lower() and t["has_audio"] is False


def bundle_radio(cad, monkeypatch, radio):
    """The bundle with #1462's `radio` as given, whatever this hub's makes."""
    was = context_bundle.build
    monkeypatch.setattr(context_bundle, "build", lambda *a, **k: {**was(*a, **k), "radio": radio})


def test_the_radio_after_it_and_the_channel_it_moved_to(tower, monkeypatch):
    cad, say, clock, kept = tower
    a = say(3, SMOKE, 5)
    cad.source_rows = lambda: [{"source": "p25:westchester:900", "record": True}]
    base = {"has_audio": True, "audio_gone": False, "transcript_kept": True, "talker": "Car 9", "radio_id": "41228"}
    items = [{**base, "id": "e1", "at": 100.0, "start": 100.0, "end": 104.0, "source": "air:HPN Tower", "channel": "HPN Tower",
              "channel_name": "Tower", "words": "smoke off the end", "evidence": True, "phase": "heard"},
             {**base, "id": "m1", "at": 160.0, "start": 160.0, "end": 163.5, "source": "p25:westchester:900", "channel": "EX 9",
              "talkgroup": 900, "channel_name": "Example 9", "words": "all units on nine", "evidence": False, "phase": "moved",
              "secret": "not for the app"},
             {"id": "e0", "at": 99.0, "channel": "HPN Tower", "channel_name": "HPN Tower", "words": "say again", "evidence": True,
              "has_audio": True, "audio_gone": False, "phase": "a later one"}]
    bundle_radio(cad, monkeypatch, {
        "items": items, "following": {"channel": "Example 9", "source": "p25:westchester:900", "since": 150.0}, "ended": None, "open": True, "capped": True,
        "moved": {"channel": "Example 9", "source": "p25:westchester:900", "at": 150.0, "how": "said"}, "empty": ""})
    d = one(cad, f"aircraft:{a['id']}")
    assert [(t["id"], t["channel"], t["text"], t["evidence"], t["phase"], t["has_audio"]) for t in d["transmissions"]] == [
        ("e1", "Tower", "smoke off the end", True, "heard", True),
        ("m1", "Example 9", "all units on nine", False, "moved", True),
        ("e0", "HPN Tower", "say again", True, "a later one", False)]              # (gone from the log: no clip to ask for)
    assert d["transmissions"][1]["duration_s"] == 3.5 and d["transmissions"][1]["unit"] == "Car 9"
    assert d["following"] == {"channel": "Example 9", "channel_key": "p25:westchester:900", "since": 150.0}
    assert d["moved"] == {"channel": "Example 9", "channel_key": "p25:westchester:900", "at": 150.0, "how": "said"}
    assert d["radio_open"] is True and d["radio_capped"] is True
    assert "not for the app" not in json.dumps(d) and "41228" not in json.dumps(d)


def test_a_channel_not_known_or_not_recorded_has_a_name_and_no_key(tower, monkeypatch):
    cad, say, clock, kept = tower
    a = say(3, SMOKE, 5)
    cad.source_rows = lambda: []                                          # (no station report: no talkgroup is played)
    bundle_radio(cad, monkeypatch, {
        "items": [{"id": "e1", "at": 1.0, "channel": "Tower", "channel_name": "Tower", "words": "smoke", "evidence": True}],
        "following": {"channel": "Example 9", "source": "p25:westchester:900", "since": 2.0},
        "moved": {"channel": "Example 9", "source": "", "at": 2.0, "how": "event"}, "open": True, "capped": False})
    d = one(cad, f"aircraft:{a['id']}")
    assert d["following"] == {"channel": "Example 9", "since": 2.0}
    assert d["moved"] == {"channel": "Example 9", "at": 2.0, "how": "event"}


@pytest.mark.parametrize("radio", (None, {}, {"items": [], "following": None, "moved": None, "ended": None, "open": False,
                                              "capped": False, "empty": "not read"}))
def test_a_bundle_without_that_radio_still_has_what_raised_it(tower, monkeypatch, radio):
    cad, say, clock, kept = tower
    a = say(3, SMOKE, 5)
    bundle_radio(cad, monkeypatch, radio)
    d = one(cad, f"aircraft:{a['id']}")
    assert [(t["id"], t["evidence"]) for t in d["transmissions"]] == [("HPNTower-3", True)]
    assert d["radio_open"] is True and d["following"]["channel_key"] == "air:HPN Tower" and "moved" not in d


def test_evidence_with_no_time_does_not_let_earlier_radio_in():
    tx = lambda i, **kw: {"id": i, "source": "", "channel": "Tower", "text": i, **kw}  # noqa: E731
    got = prealerts._radio({"radio": None, "trigger": {"items": [tx("gone", start=None), tx("own", start=100.0)]},
                            "before_after": {"items": [tx("before", start=50.0), tx("after", start=150.0)]}})
    assert [x["t"]["id"] for x in got] == ["gone", "own", "after"]


# -- radio intel ----------------------------------------------------------------------------------------------------------

def test_radio_intel_is_only_for_whom_the_radio_alerts_are_allowed(intel):  # noqa: F811
    cad, ev, old = intel
    pid = f"radio:{ev.id}"
    assert cad.intel.events.get(ev.id).pushed_at                                   # (one people were told of)
    assert listed(cad, "val") == listed(cad, "jordan") == [] and one(cad, pid, "val") is None is one(cad, pid, "jordan")
    [row] = listed(cad, "casey")
    assert (row["id"], row["source"], row["status"], row["at"]) == (pid, "intel", "open", ev.first_at)
    assert "Sample St" in row["about"]
    d = one(cad, pid, "casey")
    assert [t["evidence"] for t in d["transmissions"]] == [True, False]
    said = json.dumps(d)
    assert "Blind corner" not in said and "two cars" not in said                    # a site's notes, an old call's comments
    cad.pushes = SimpleNamespace()
    cad.settings.post("notify", {"key": "devices", "action": "set", "policy": {"radio": {"min_role": "viewer"}},
                                 "operator": "Casey"})
    assert [r["id"] for r in listed(cad, "val")] == [pid] and one(cad, pid, "val")["id"] == pid


def test_an_intel_one_is_taken_over_by_the_call_made_from_it_and_not_by_one_near_it(intel):  # noqa: F811
    cad, ev, old = intel
    call = cad.create({"type": "MVA", "address": "Sample St & Test Rd", "lat": 41.01, "lon": -73.67, "operator": "Lt. Example"})
    by = {"operator": "Lt. Example"}

    def tie(**kw):
        with cad.store.tx() as db:
            db.execute("UPDATE intel_events SET " + ", ".join(f"{k} = ?" for k in kw), tuple(kw.values()))
        cad.clock.t += 5
        return listed(cad, "casey")[0]
    row = tie(near_incident=call["id"])
    assert (row["status"], row["incident_id"], row["near_incident_id"]) == ("open", None, str(call["id"]))
    row = tie(incident_id=call["id"])
    assert row["incident_id"] == str(call["id"]) and "near_incident_id" not in row
    cad.close(call["id"], {"disposition": "COMPLETE", **by})
    row = tie(near_incident=old["id"])                                # closed: still taken over; near one closed: not said
    assert row["status"] == "open" and row["incident_id"] == str(call["id"]) and "near_incident_id" not in row


# -- one event in both tables ----------------------------------------------------------------------------------------------

MAYDAY = "November one two three alfa bravo, mayday mayday mayday"


def both(tower, mode):
    """The tower's mayday through the old watch and through intel's airport pack, wired as the hub's app has them; `mode`
    says which of the two pushes. (cad, say, the pre-alert, the intel event)"""
    cad, say, clock, _kept = tower
    if mode == "intel":
        cad.settings._commit([("intel", "airport_prealerts", "intel")], "test", [("system", "intel/test", None, "test")])
    cad.intel.notifier = FakeNotifier()
    cad.intel.notifier.enabled = cad.airport_alerts.notifier.enabled = True
    cad.intel.airport = AirportContext(aircraft=lambda: [], clock=clock)
    cad.intel.reload()
    assert cad.intel.airport_mode() == mode
    w = say.watch
    w.prealerts, w.on_pushed = cad.intel.airport_pushing, cad.intel.legacy_pushed
    a = say(1, MAYDAY, 0)
    cad.intel.consider("HPNTower-1")
    cad.intel.drain()
    [e] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    return cad, say, a, e


def test_the_watch_pushed_it_its_pre_alert_stands_for_both(tower):
    cad, say, a, e = both(tower, "legacy")
    assert "pushed" in cad.airport_alerts.get(a["id"])["data"]
    assert e.pushed_at is not None and e.mode == "log"                             # (marked by the watch's push)
    mine, twin = f"aircraft:{a['id']}", f"radio:{e.id}"
    for who in ("val", "casey"):
        assert [r["id"] for r in listed(cad, who)] == [mine], who
    assert one(cad, twin, "casey")["id"] == mine and one(cad, twin, "val") is None
    cad.airport_alerts.dismiss(a["id"], {"operator": "Lt. Example"})
    assert cad.intel.events.get(e.id).status == "open"
    assert [(r["id"], r["status"]) for r in listed(cad, "casey")] == [(mine, "dismissed")]        # nothing left on top


def test_the_airport_pack_pushed_it_its_event_stands_for_whom_may_see_it(tower):
    cad, say, a, e = both(tower, "intel")
    assert cad.intel.notifier.sent and e.mode == "push" and "pushed" not in cad.airport_alerts.get(a["id"])["data"]
    mine, twin = f"aircraft:{a['id']}", f"radio:{e.id}"
    assert [r["id"] for r in listed(cad, "casey")] == [twin] and [r["id"] for r in listed(cad, "val")] == [mine]
    assert one(cad, mine, "casey")["id"] == twin and one(cad, mine, "val")["id"] == mine
    assert one(cad, twin, "casey")["id"] == twin and one(cad, twin, "val") is None


def test_twins_that_cannot_be_read_are_two_rows(tower, monkeypatch):
    cad, say, a, e = both(tower, "legacy")
    monkeypatch.setattr(airrows, "twins", lambda *x: 1 / 0)
    assert len(listed(cad, "casey")) == 2


def test_the_place_is_no_more_exact_than_its_push(intel):  # noqa: F811
    cad, ev, old = intel
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET label_full = '123 Example Ave', precision = 'address', confirmed = 0, "
                   "lat = 41.012345, lon = -73.678912, radius_m = 20")
    cad.clock.t += 5
    [row] = listed(cad, "casey")
    d = one(cad, row["id"], "casey")
    assert d["place"]["label"] == row["about"] == "Example Ave, 100 blk (unconfirmed)" and "123 Example" not in json.dumps(d)
    assert {k: d["place"][k] for k in ("lat", "lon", "radius_m", "approximate")} \
        == {"lat": 41.012, "lon": -73.679, "radius_m": 150.0, "approximate": True}
    assert "41.0123" not in json.dumps(d) and "73.6789" not in json.dumps(d)
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET radius_m = 400")                      # a wider circle stays as wide
    cad.clock.t += 5
    assert one(cad, row["id"], "casey")["place"]["radius_m"] == 400
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET confirmed = 1")
    cad.clock.t += 5
    place = one(cad, row["id"], "casey")["place"]
    assert (place["label"], place["lat"], place["lon"]) == ("123 Example Ave", 41.012345, -73.678912)


def test_an_intel_event_nobody_was_told_of_is_not_there(intel):  # noqa: F811
    cad, ev, old = intel
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET pushed_at = NULL, suppressed = 'near_incident'")
    assert listed(cad, "casey") == [] and one(cad, f"radio:{ev.id}", "casey") is None


def test_an_intel_one_dismissed_says_so_and_not_by_whom(intel):  # noqa: F811
    cad, ev, old = intel
    listed(cad, "casey")
    cad.intel_admin.dismiss(ev.id, {"operator": "Lt. Example"})
    cad.clock.t += 5
    [row] = listed(cad, "casey")
    assert row["end_text"] == "Dismissed" and "Lt. Example" not in json.dumps(one(cad, row["id"], "casey"))


# -- the shape, and the ids -----------------------------------------------------------------------------------------------

def test_every_field_served_is_in_the_schema(level, intel):  # noqa: F811
    w, (cad, ev, _old) = level, intel
    a = w.radio(20, DECLARE)
    schema = load("schemas/PrealertDetail.yaml")
    for c, pid, who in ((w.cad, f"aircraft:{a['id']}", "val"), (cad, f"radio:{ev.id}", "casey")):
        [row] = listed(c, who)
        has, needs = fields(load("schemas/Prealert.yaml"))
        assert needs <= set(row) <= has
        d = one(c, pid, who)
        has, needs = fields(schema)
        assert needs <= set(d) <= has
        parts = {k: v for x in parts_of(schema) for k, v in x.get("properties", {}).items()}
        for name, item in (("transmissions", parts["transmissions"]["items"]), ("aircraft_words", parts["aircraft_words"]["items"]),
                           ("facts", parts["facts"]["items"])):
            has, needs = fields(item)
            assert all(needs <= set(x) <= has for x in d[name]), name
        if d["place"]:
            assert not errors(load("schemas/PrealertPlace.yaml"), d["place"])


@pytest.mark.parametrize("pid", ("aircraft:999", "radio:999", "aircraft:01", "aircraft:", "phone:1", "1", "aircraft:1x",
                                 "aircraft:1234567890123"))
def test_an_id_that_is_none_is_a_404(tower, pid):
    cad, say, *_ = tower
    say(3, SMOKE, 5)
    assert one(cad, pid, "casey") is None


def test_an_etag_answers_304_until_it_changes(level):
    w = level
    a = w.radio(20, DECLARE)
    v1, path = v1_for(w.cad), f"/api/v1/prealerts/aircraft:{a['id']}"
    tag = get(v1, path)[2]["ETag"]
    assert get(v1, path, **{"If-None-Match": tag})[0] == 304
    w.radio(100, "Engine 99 to 60 Control, staged at the gate")
    status, body, _ = get(v1, path, **{"If-None-Match": tag})
    assert status == 200 and len(body["transmissions"]) == 2


@pytest.mark.parametrize("data", ("[1]", "null", "7", "{", '"x"', ""))
def test_a_row_whose_data_is_no_object_is_still_listed_and_opens(level, data):
    w = level
    a, b = w.radio(20, DECLARE), w.alerts.raise_alert(AirportAlert("atc", "bird", "y", "HPN ATC: bird", push=False))[0]
    with w.cad.store.tx() as db:
        db.execute("UPDATE airport_alerts SET data = ? WHERE id = ?", (data, a["id"]))
    assert {r["id"] for r in listed(w.cad)} == {f"aircraft:{a['id']}", f"aircraft:{b['id']}"}
    assert one(w.cad, f"aircraft:{a['id']}")["title"] and w.alerts.state()["open"]


def test_a_row_that_cannot_be_made_is_left_out_alone_and_logged_once(level, intel):  # noqa: F811
    w, (cad, ev, _old) = level, intel
    a, b = w.radio(20, DECLARE), w.alerts.raise_alert(AirportAlert("atc", "bird", "y", "HPN ATC: bird", push=False))[0]
    with w.cad.store.tx() as db:
        db.execute("UPDATE airport_alerts SET data = '{\"aircraft\": 7, \"alert_level\": [1]}' WHERE id = ?", (a["id"],))
    said = []
    read = prealerts.Prealerts(w.cad, w.clock, said.append)
    for _ in range(3):
        assert [r["id"] for r in read.build()[0].rows] == [f"aircraft:{b['id']}"]
    assert len(said) == 1 and f"aircraft:{a['id']}" in said[0]
    assert one(w.cad, f"aircraft:{a['id']}") is None
    with cad.store.tx() as db:
        db.execute("UPDATE intel_events SET until = 'x', status = 'open'")
    assert prealerts.Prealerts(cad, cad.clock, said.append).build()[0].rows == []


def test_a_list_that_cannot_be_read_is_left_out_and_costs_nothing_else(level, monkeypatch):
    w = level
    monkeypatch.setattr(w.alerts, "recent", lambda *a, **k: 1 / 0)
    status, body, _ = get(v1_for(w.cad), "/api/v1/snapshot")
    assert status == 200 and "prealerts" not in body and body["units"]


# -- the change stream ----------------------------------------------------------------------------------------------------

def heard(phone, seconds=2.0) -> list:
    """The `prealert` changes that arrive within `seconds`."""
    end, got = time.monotonic() + seconds, []
    while (left := end - time.monotonic()) > 0:
        try:
            e = phone.events.get(timeout=left)
        except Exception:  # noqa: BLE001 - queue.Empty
            break
        if e[0] == "change" and e[2]["kind"] == "prealert":
            got.append(e[2])
    return got


def test_a_phone_hears_of_an_airport_one_and_only_an_admin_of_intel(tmp_path, monkeypatch):
    hub = Real(tmp_path, monkeypatch, ("auth", "reads", "stream"))
    try:
        viewer, admin = Phone(hub, RIVA), Phone(hub, "lee@example.org")
        viewer.quiet(1.5)
        cad = hub.app.cad
        a, _ = cad.airport_alerts.raise_alert(AirportAlert("atc", "emergency", "x", "HPN ATC: emergency", push=False))
        [c] = heard(viewer)
        [row] = viewer.get("/api/v1/snapshot")["prealerts"]
        assert (c["id"], c["rev"]) == (f"aircraft:{a['id']}", row["rev"])
        cad.airport_alerts.update_id(a["id"], data={"x": 1})              # its details move: nothing for a phone to read
        assert heard(viewer) == []
        heard(admin, 0.2)
        now = time.time()
        ev = _event(now)
        cad.intel.events.save(ev)                                          # intel's own write: no CAD commit
        assert [c["id"] for c in heard(admin)] == [f"radio:{ev.id}"] and heard(viewer, 0.2) == []
        assert [r["source"] for r in admin.get("/api/v1/snapshot")["prealerts"]] == ["intel", "airport"]
        assert [r["source"] for r in viewer.get("/api/v1/snapshot")["prealerts"]] == ["airport"]
        listed = viewer.get("/api/v1/changes?after=0&epoch=" + c["epoch"])["changes"]
        assert all(not x["id"].startswith("radio:") for x in listed)
    finally:
        hub.stop()


def follower(cad):
    """The recorder's follower of the pre-alerts, with the heads it left: look() gives what a flush would log."""
    reads, said = v1_for(cad).reads, []
    f, heads = PrealertsFollow(reads, lambda flag: True, said.append, cad.clock), {}

    def look() -> dict:
        got = {i: r for i, r in f(dict(heads)).items() if heads.get(i, "") != r}
        f.written()
        for i, r in got.items():
            heads[i] = r
            if not r:
                del heads[i]
        return {i: r for i, r in got.items() if r is not None}
    return f, look, said


def test_the_radio_of_an_open_alert_sends_no_change_and_its_words_one_in_five_seconds(level):
    w = level
    w.radio(20, DECLARE)
    f, look, _said = follower(w.cad)
    look()
    for i in range(30):
        w.radio(21 + i, f"Engine 99 to 60 Control, staged at gate {i}")
        assert look() == {}
    pid, sent = w.alerts.state()["open"][0]["id"], []
    for i in range(20):                                                 # a new title every second
        w.at(60 + i)
        w.alerts.update_id(pid, data={"alert_level": {"level": 1, "type": f"Example {i}"}})
        if look():
            sent.append(w.clock())
    assert len(sent) == 4 and min(b - a for a, b in zip(sent, sent[1:])) >= PREALERT_GAP_S
    w.at(80.5)
    due = f.due
    assert due is not None and due <= sent[-1] + PREALERT_GAP_S          # the last one is not lost
    w.at(80.6)
    w.alerts.dismiss(pid, {"operator": "Lt. Example"})
    assert list(look()) == [f"aircraft:{pid}"]                          # its end waits for nothing


def test_a_list_that_cannot_be_read_never_fails_the_other_followers(level, monkeypatch):
    w = level
    a = w.radio(20, DECLARE)
    f, look, said = follower(w.cad)
    look()
    was = w.alerts.recent
    monkeypatch.setattr(w.alerts, "recent", lambda *x, **k: 1 / 0)
    assert [look(), look()] == [{}, {}] and f.failed is False and len(said) == 1 and f.due > w.clock()
    monkeypatch.setattr(w.alerts, "recent", was)
    w.alerts.dismiss(a["id"], {"operator": "Lt. Example"})
    assert list(look()) == [f"aircraft:{a['id']}"]


def test_an_intel_event_whose_twin_is_raised_is_gone_for_the_stream(tower):
    cad, say, clock, _kept = tower
    cad.airport_alerts.notifier.enabled = True                          # (the watch pushes it: its pre-alert stands)
    ev = _event(clock())
    ev.pack = ev.domain = "airport"
    ev.category, ev.traffic_ids = "emergency", ["HPNTower-1"]
    cad.intel.events.save(ev)
    _f, look, _said = follower(cad)
    assert f"radio:{ev.id}" in look()
    a = say(1, MAYDAY, 1)
    got = look()
    assert got[f"radio:{ev.id}"] == "" and got[f"aircraft:{a['id']}"]


def test_who_may_see_radio_intel_changes_and_every_phone_is_told(intel):  # noqa: F811
    cad, ev, _old = intel
    _f, look, _said = follower(cad)
    look()
    cad.pushes = SimpleNamespace()
    cad.settings.post("notify", {"key": "devices", "action": "set", "policy": {"radio": {"min_role": "viewer"}},
                                 "operator": "Casey"})
    assert list(look()) == [ACCESS] and look() == {}
    with cad.store.tx() as db:
        db.execute("UPDATE operators SET role = 'admin' WHERE email = 'val@example.org'")
    changed = look()
    assert list(changed) == [ACCESS] and "example.org" not in changed[ACCESS]
    visible = reads_visible(v1_for(cad).reads)
    phone = SimpleNamespace(device_id="d", email="jordan@example.org")
    cad.settings.post("notify", {"key": "devices", "action": "set", "policy": {"radio": {"min_role": "admin"}},
                                 "operator": "Casey"})
    assert visible(phone, SimpleNamespace(kind="prealert", id=ACCESS))                # (who may no more is told as well)
    assert not visible(phone, SimpleNamespace(kind="prealert", id=f"radio:{ev.id}"))


def _event(now, n=0):
    from sizeup.intel.model import Event
    return Event(domain="police", pack="police", category="shots", subject=f"s{n}", source_key="p25:other:1", first_at=now - n,
                 last_at=now, until=now + 1800, status="open", mode="push", pushed_at=now, updated_at=now,
                 label_full=f"{100 + n} Example Ave", precision="address", town="Sample")


# -- what a read costs ------------------------------------------------------------------------------------------------------

def fifty(cad):
    """50 airport pre-alerts of the last day with a dozen transmissions each, 3 open, among 400 older ones."""
    now, words = cad.clock(), "Citation with a flap problem, five mile final runway 16, " * 3
    data = json.dumps({"snippets": [{"id": f"t{i}", "at": now, "channel": "HPN Tower", "text": words, "hits": []}
                                    for i in range(12)], "aircraft": [{"callsign": "N100EX", "type": "C560"}]})
    with cad.store.tx() as db:
        db.executemany("INSERT INTO airport_alerts (source, kind, subject, at, updated_at, title, data, status, outcome_at) "
                       "VALUES ('atc', 'emergency', ?, ?, ?, 'HPN ATC: emergency', ?, ?, ?)",
                       [(str(i), t, t, data, "open" if i < 3 else "ended", None if i < 3 else t)
                        for i in range(450) for t in (now - (i * 600 if i < 50 else 86400 * 2 + i * 1000),)])


def test_a_read_uses_the_indexes_and_reads_no_json_again(tmp_path, monkeypatch):
    w = World()
    people(w.cad)
    fifty(w.cad)
    for i in range(3):
        w.cad.intel.events.save(_event(w.clock(), i))
    asked, q = [], w.cad.store.q
    monkeypatch.setattr(w.cad.store, "q", lambda sql, args=(): (asked.append((sql, args)), q(sql, args))[1])
    read = w.cad and prealerts.Prealerts(w.cad, w.clock, print)
    rows = read.build()[0].rows
    assert len(rows) == 53 and [r["status"] for r in rows[:6]] == ["open"] * 6
    first = len(asked)
    for sql, args in asked:
        plan = " ".join(r["detail"] for r in q("EXPLAIN QUERY PLAN " + sql, args))
        assert "SCAN" not in plan.replace("SCAN i ", "").replace("SCAN source_health ", ""), plan     # (one row a feed)
    assert "airport_alerts_status" in str([q("EXPLAIN QUERY PLAN " + s, a) for s, a in asked])
    assert "intel_events_told" in str([q("EXPLAIN QUERY PLAN " + s, a) for s, a in asked])
    del asked[:]
    monkeypatch.setattr(prealerts, "airport_row", lambda *a: 1 / 0)          # nothing changed: nothing is made again
    assert read.build()[0].rows == rows
    assert first == 5 and len(asked) == 4 and not any("SELECT id, data" in s for s, _ in asked)


def test_many_phones_share_one_read(level, monkeypatch):
    w = level
    a = w.radio(20, DECLARE)
    v1, built = v1_for(w.cad), []
    was = prealerts.context_bundle.build
    monkeypatch.setattr(prealerts.context_bundle, "build", lambda *x, **k: (built.append(1), was(*x, **k))[1])
    for _ in range(20):
        assert get(v1, f"/api/v1/prealerts/aircraft:{a['id']}")[0] == 200
    assert len(built) == 1


def test_the_schemas_refuse_a_row_without_its_status():
    bad = {k: v for k, v in load("examples/Prealert.yaml").items() if k != "status"}
    assert list(Draft202012Validator(load("schemas/Prealert.yaml")).iter_errors(bad)) and DOC


@pytest.mark.parametrize("ac,said", [
    ({"callsign": "N100EX", "type": "C172"}, "N100EX (C172)"),
    ({"callsign": "N100EX", "type": "C172", "status": "confirmed"}, "N100EX (C172)"),
    ({"callsign": "N100EX", "type": "C172", "status": "probable"}, "Probable N100EX (C172)"),
    ({"callsign": "N100EX", "status": "probable", "picked": True}, "N100EX"),
    ({"status": "probable"}, "")])
def test_an_aircraft_nobody_named_is_called_probable_in_the_row(ac, said):
    assert prealerts._plane(ac) == said
