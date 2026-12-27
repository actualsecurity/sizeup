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
from sizeup.api.v1 import prealerts
from sizeup.api.v1.rev import rev_of
from sizeup.cad.airport_alerts import AirportAlert
from tests import openapi_spec as oas
from tests.test_airport_watch import DECLARE, World
from tests.test_api_v1_auth import RIVA
from tests.test_api_v1_change_kinds import Phone, Real
from tests.test_api_v1_reads import DOC, conforms, get, v1_for
from tests.test_api_v1_responders_spec import errors, load
from tests.test_prealert_info import airport, intel  # noqa: F401 - fixtures
from tests.test_roles import people

SMOKE = "Westchester tower, JetBlue 1234, we see what looks like a brush fire off the departure end, maybe a mile"


@pytest.fixture
def tower(airport):  # noqa: F811
    airport[0].channel_record = lambda label: True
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
                   "title": "HPN Alert 1 · standby", "about": "Citation · flaps · 5 mi final RWY 16", "at": a["at"],
                   "status": "open", "incident_id": None, "rev": row["rev"]}
    assert row["rev"] == rev_of({k: v for k, v in row.items() if k != "rev"})
    w.radio(300, "Engine 99 to 60 Control, we are staged at the gate")
    d = one(w.cad, row["id"])
    assert [(t["text"][:12], t["evidence"], t["has_audio"]) for t in d["transmissions"]] \
        == [("60 Control, ", True, True), ("Engine 99 to", False, True)]
    assert d["radio_open"] is True
    assert d["following"] == {"channel": d["transmissions"][0]["channel"],
                              "channel_key": d["transmissions"][0]["channel_key"], "since": a["at"]}
    assert {f["label"] for f in d["facts"]} == {"Alert"}
    w.radio(600, "60 Control, car 9901, the aircraft from the alert level one is safely on the ground")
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
    rows, _ = read.build()
    assert len(rows) == 53 and [r["status"] for r in rows[:6]] == ["open"] * 6
    first = len(asked)
    for sql, args in asked:
        plan = " ".join(r["detail"] for r in q("EXPLAIN QUERY PLAN " + sql, args))
        assert "SCAN" not in plan.replace("SCAN i ", ""), plan
    assert "airport_alerts_status" in str([q("EXPLAIN QUERY PLAN " + s, a) for s, a in asked])
    assert "intel_events_told" in str([q("EXPLAIN QUERY PLAN " + s, a) for s, a in asked])
    del asked[:]
    monkeypatch.setattr(prealerts, "airport_row", lambda *a: 1 / 0)          # nothing changed: nothing is made again
    assert read.build()[0] == rows
    assert first == 3 and len(asked) == 2 and not any("data" in s for s, _ in asked)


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
