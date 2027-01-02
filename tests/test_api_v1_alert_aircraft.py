"""An airport alert's own aircraft in the app (#1464, docs/mobile-api.md section 4.5), with invented flights."""
from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

from sizeup import aircraft as air
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.switches import Switches
from sizeup.cad.airport_alerts import AirportAlert
from tests import openapi_spec as oas
from tests.test_api_v1_prealerts import level, listed  # noqa: F401 - level: a fixture
from tests.test_api_v1_reads import TICK, conforms, get, resolver

PATH = "/api/v1/prealerts/{id}/aircraft"
ON = {"reads": True, "alert_aircraft": True}


def read(w, pid, who="val", flags=ON, **headers):
    v1 = V1(switches=Switches(lambda: True, lambda: flags), resolver=resolver, cad=w.cad,
            limits=Limits(clock=lambda: float(next(TICK))))
    return get(v1, PATH.replace("{id}", pid), who=who, **headers)


def sky(w, lat=41.03, **more):
    """The aircraft layer as it is after one read that had this aircraft in it."""
    def no_fetch(*a, **k):
        raise AssertionError("a read of the API fetched from a source")
    x = getattr(w.cad, "aircraft_layer", None)
    if x is None:
        x = w.cad.aircraft_layer = air.AircraftLayer(
            registry=False, fetch=no_fetch, clock=w.cad.clock, log=lambda _: None, airlines={},
            adsbfi_url="http://adsbfi.invalid", adsblol_url="http://adsblol.invalid")
    now = w.cad.clock()
    x.tracks.update(air.parse_snapshot({"now": now, "aircraft": [
        {"hex": "a00001", "flight": "N123SA", "t": "SR22", "lat": lat, "lon": -73.69, "alt_baro": 1800, "gs": 110,
         "track": 340, "baro_rate": -600, "seen": 0, "seen_pos": 0, "type": "adsb_icao", **more}]}))
    x.view = x._view()
    x.st.update(at=now, fetched=now, seq=x.st["seq"] + 1)
    return x


def emergency(w, **kw):
    """An ADS-B emergency's pre-alert about the aircraft in the sky."""
    sky(w)
    alarm = w.cad.alarms.on_aircraft({"hex": "a00001", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                      "callsign": "N123SA", "type": "SR22", "at": w.cad.clock()}, push=False)
    a, _ = w.alerts.raise_alert(AirportAlert("adsb", "squawk", "a00001", "ADS-B: 7700", alarm_id=alarm, push=False,
                                             aircraft=[{"callsign": "N123SA", "hex": "a00001", "type": "SR22"}], **kw))
    return f"aircraft:{a['id']}", alarm


def test_the_spec_has_the_path_and_its_example_fits():
    import yaml
    doc = oas.spec()
    validate(doc)
    assert set(doc["paths"][PATH]) == {"get"}
    schema = oas.bundle(yaml.safe_load((oas.SPEC_DIR / "schemas/AlertAircraft.yaml").read_text()),
                        oas.SPEC_DIR / "schemas" / "x")
    Draft202012Validator(schema).validate(yaml.safe_load((oas.SPEC_DIR / "examples/AlertAircraft.yaml").read_text()))


def test_the_alerts_aircraft_live_with_its_trail(level):  # noqa: F811
    w = level
    pid, alarm = emergency(w)
    w.at(5)
    x = sky(w, lat=41.035)
    status, body, headers = read(w, pid)
    assert status == 200, body
    conforms(body, "GET", PATH)
    ac = body["aircraft"]
    assert (ac["id"], ac["callsign"], ac["type"], ac["status"]) == ("a00001", "N123SA", "SR22", "identified")
    assert ac["live"] and (ac["lat"], ac["altitude_ft"], ac["speed_kt"]) == (41.035, 1800, 110)
    assert len(ac["trail"]) == 2 and body["open"] and not body["stale"] and body["every_s"] == air.PRIMARY_S
    assert x.demanded() and not x._wake.is_set()
    assert body["credits"] and body["credits"][0]["url"].startswith("https://")
    assert read(w, pid, **{"If-None-Match": headers["ETag"]})[0] == 304
    assert read(w, f"aircraft:squawk-{alarm}")[1]["aircraft"]["id"] == "a00001"     # the alarm's own id


def test_a_position_that_is_old_is_never_called_live(level):  # noqa: F811
    w = level
    pid, _ = emergency(w)
    was = w.cad.clock()
    w.at(200)
    status, body, _ = read(w, pid)
    assert status == 200 and body["stale"]
    assert not body["aircraft"]["live"] and body["aircraft"]["fix_at"] == pytest.approx(was, abs=1)
    w.cad.aircraft_layer = None                                                    # no layer at all: what was recorded
    status, body, _ = read(w, pid)
    assert status == 200 and body["stale"] and not body["aircraft"]["live"] and body["credits"] == []


def test_an_alarm_with_no_pre_alert_listed_still_has_its_aircraft(level):  # noqa: F811
    w = level
    sky(w)
    alarm = w.cad.alarms.on_aircraft({"hex": "a00001", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                      "at": w.cad.clock()}, push=False)
    status, body, _ = read(w, f"aircraft:squawk-{alarm}")
    assert status == 200 and body["open"] and body["aircraft"]["live"] and body["aircraft"]["callsign"] == "N123SA"
    w.cad.alarms.aircraft_cleared({"hex": "a00001"}, alarm, "squawk ended", push=False)
    body = read(w, f"aircraft:squawk-{alarm}")[1]
    assert not body["open"] and not body["aircraft"]["live"]


def test_none_named_and_none_to_see(level):  # noqa: F811
    w = level
    w.radio(0, "Westchester airport, alert one, a Cirrus with a rough running engine")
    [row] = listed(w.cad)
    status, body, _ = read(w, row["id"])
    assert status == 200, body
    conforms(body, "GET", PATH)
    assert read(w, "aircraft:999999")[0] == 404 and read(w, "radio:999999")[0] == 404
    assert read(w, "aircraft:squawk-999999")[0] == 404
    for flags in ({"reads": True}, {"alert_aircraft": True}):
        assert read(w, row["id"], flags=flags)[0] == 404
    assert read(w, row["id"], who=None)[0] == 401


def test_an_emergency_over_says_so_whoever_acknowledged_it(level):  # noqa: F811
    w = level
    sky(w)
    alarm = w.cad.alarms.on_aircraft({"hex": "a00001", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                      "at": w.cad.clock()}, push=False)
    w.cad.alarms.acknowledge(alarm, {"operator": "Lt. Example"})
    status, body, _ = get(V1(switches=Switches(lambda: True, lambda: ON), resolver=resolver, cad=w.cad,
                             limits=Limits(clock=lambda: float(next(TICK)))), "/api/v1/alarms")
    assert status == 200
    conforms(body, "GET", "/api/v1/alarms")
    assert ["ended_at" in a for a in body["items"]] == [False]
    w.at(90)
    w.cad.alarms.aircraft_cleared({"hex": "a00001"}, alarm, "squawk ended", push=False)
    a = w.cad.alarms.get(alarm)
    assert a["ended_at"] == w.cad.clock() and a["ack_by"] == "Lt. Example"
    v1 = V1(switches=Switches(lambda: True, lambda: ON), resolver=resolver, cad=w.cad,
            limits=Limits(clock=lambda: float(next(TICK))))
    body = get(v1, "/api/v1/alarms")[1]
    conforms(body, "GET", "/api/v1/alarms")
    assert [x["ended_at"] for x in body["items"]] == [w.cad.clock()]


def test_the_phones_ending_goes_by_it_and_an_old_row_ends_no_differently(level):  # noqa: F811
    from sizeup.push import sources
    w = level
    sky(w)
    alarm = w.cad.alarms.on_aircraft({"hex": "a00001", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                      "at": w.cad.clock()}, push=False)
    w.cad.alarms.acknowledge(alarm, {"operator": "Lt. Example"})
    told = lambda: sources.alarms(w.cad, w.cad.clock(), 0.0)[0]  # noqa: E731
    assert not told().ended and told().title == "Aircraft emergency near HPN"
    # as a database from before holds one acknowledged and then ended: no ended_at, so nothing new to say
    w.cad.store.db.execute("UPDATE alarms SET updated_at = updated_at WHERE id = ?", (alarm,))
    assert not told().ended
    w.cad.alarms.aircraft_cleared({"hex": "a00001"}, alarm, "squawk ended", push=False)
    assert told().ended and told().title == "Aircraft emergency ended" and "Lt. Example" not in told().body
