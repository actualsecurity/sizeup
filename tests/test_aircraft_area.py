"""Settings > System > Aircraft area: the feed radius, the local / overhead split and the squawk push ceiling follow the
Setting, live. Invented aircraft only."""

import json

import pytest

from sizeup import aircraft as A
from sizeup.aircraft import Snapshot, classify
from sizeup.cad.service import Cad, Settings
from tests.test_aircraft import PROC, FakeFetch, layer, plane
from tests.test_unit_follow import Clock as CadClock

OP = {"operator": "Lt. Example"}
T = 1792003084.501


def cad_with_layer(**kw):
    c = Cad(Settings(), log=lambda m: None, clock=CadClock())
    ly = layer(**kw)
    c.aircraft_layer = ly
    return c, ly


def test_defaults_are_the_configs_and_the_page_says_so():
    c, ly = cad_with_layer(radius_nm=12.0, ceiling_ft=5000.0)
    page = c.settings.page()["aircraft_area"]
    assert {k: (v["value"], v["default"], v["edited"]) for k, v in page.items()} == {
        "radius_nm": (12.0, 12.0, False), "ceiling_ft": (5000.0, 5000.0, False), "watch_ceiling_ft": (18000.0, 18000.0, False)}
    assert page["radius_nm"]["min"] < 15 < page["radius_nm"]["max"] == 40


def test_set_reset_audit_and_validation():
    c, ly = cad_with_layer()
    out = c.settings.post("aircraft_area", {"action": "set", "key": "radius_nm", "value": 25, **OP})
    assert out["aircraft_area"]["radius_nm"] == {**out["aircraft_area"]["radius_nm"], "value": 25.0, "default": 15.0, "edited": True}
    assert ly.radius_nm == 25.0 and ly.area() == {"radius_nm": 25.0, "ceiling_ft": 6000.0, "watch_ceiling_ft": 18000.0}
    for key, bad in (("radius_nm", 41), ("radius_nm", 1), ("ceiling_ft", 500), ("ceiling_ft", 18001), ("ceiling_ft", 0),
                     ("watch_ceiling_ft", 500), ("watch_ceiling_ft", -1), ("radius_nm", "15"), ("radius_nm", True), ("radius_nm", None)):
        with pytest.raises(Exception):
            c.settings.post("aircraft_area", {"action": "set", "key": key, "value": bad, **OP})
    with pytest.raises(Exception):
        c.settings.post("aircraft_area", {"action": "set", "key": "nope", "value": 5, **OP})
    c.settings.post("aircraft_area", {"action": "reset", "key": "radius_nm", **OP})
    assert ly.radius_nm == 15.0 and c.settings.page()["aircraft_area"]["radius_nm"]["edited"] is False
    assert c.settings.export()["overrides"].get("aircraft_area") in (None, {})


def test_no_limit_is_zero_and_applies_live():
    c, ly = cad_with_layer()
    c.settings.post("aircraft_area", {"action": "set", "key": "watch_ceiling_ft", "value": 0, **OP})
    assert ly.watch_ceiling_ft is None and ly.area()["watch_ceiling_ft"] == 0
    c.settings.post("aircraft_area", {"action": "reset", "key": "watch_ceiling_ft", **OP})
    assert ly.watch_ceiling_ft == 18000.0


def test_the_feed_query_follows_the_radius_and_asks_again_at_once():
    f = FakeFetch()
    ly = layer(fetch=f)
    feed = ly.feeds[0]
    assert feed.url.endswith("/15")
    ly.apply_area({"radius_nm": 30})
    assert feed.url.endswith("/30") and feed.st["next"] == 0.0 and ly.tracks.radius_nm == 30.0
    ly.apply_area({})
    assert feed.url.endswith("/15")


def test_local_and_overhead_follow_the_ceiling_and_the_radius():
    here = dict(lat=41.00, lon=-73.66, track=90.0)          # a few nm from the field
    assert classify(plane(alt_baro=5000, **here), PROC, 6000, 15).kind == A.LOW
    assert classify(plane(alt_baro=7000, **here), PROC, 6000, 15).kind == A.OVERHEAD
    assert classify(plane(alt_baro=7000, **here), PROC, 8000, 15).kind == A.LOW
    assert classify(plane(alt_baro=35000, **here), PROC, 6000, 15).kind == A.OVERHEAD
    out = dict(lat=41.20, lon=-73.70, alt_baro=5000)         # about 8 nm out
    assert classify(plane(**out), PROC, 6000, 15).kind == A.LOW
    assert classify(plane(**out), PROC, 6000, 5).kind == A.OVERFLIGHT                 # outside a 5 nm radius
    assert classify(plane(**{**out, "alt_baro": 9000}), PROC, 6000, 5).kind == A.OVERFLIGHT


def test_overhead_is_its_own_light_list_and_the_picture_follows_the_setting():
    ly = layer()
    ly.tracks.update(Snapshot(T, (plane(hex="abc123", flight="N123SA", lat=41.00, lon=-73.66, alt_baro=9000, track=90.0),
                                  plane(hex="abc124", flight="SMP45", lat=41.00, lon=-73.65, alt_baro=3000, track=90.0))))
    v = ly._view()
    assert [a["cs"] for a in v] == ["SMP45"] and [a["cs"] for a in ly.overhead] == ["N123SA"]
    assert set(ly.overhead[0]) == {"hex", "cs", "type", "lat", "lon", "alt", "gs", "trk", "dist", "age"}
    ly.apply_area({"ceiling_ft": 10000})
    v = ly._view()
    assert sorted(a["cs"] for a in v) == ["N123SA", "SMP45"] and ly.overhead == []
    ly.apply_area({"ceiling_ft": 10000, "radius_nm": 3})
    assert ly._view() == [] and ly.overhead == []
    assert ly.public()["area"] == {"radius_nm": 3.0, "ceiling_ft": 10000.0, "watch_ceiling_ft": 18000.0}


def emergencies(ly, **kw):
    got = []
    ly.on_emergency = lambda ev: got.append(ev) or 1
    for dt in (0.0, 2.0):                      # two messages: a squawk is confirmed by the second (#1070, A.CONFIRM_S)
        ly.tracks.update(Snapshot(T + dt, (plane(hex="e00001", flight="TEST1", squawk="7700", gs=300.0, **kw),)))
        ly._watch(ly.tracks.now)
    return got


def test_the_squawk_watch_radius_follows_the_setting_and_its_ceiling_stays_18000():
    spot = dict(lat=41.00, lon=-73.66, alt_baro=9000, track=90.0)         # about 4 nm out
    assert len(emergencies(layer(), **spot)) == 1
    ly = layer()
    ly.apply_area({"radius_nm": 3})
    assert emergencies(ly, **spot) == []
    far = dict(lat=41.20, lon=-73.66, alt_baro=9000, track=90.0)          # about 8 nm out
    assert emergencies(layer(), **far) and not emergencies(layer(radius_nm=5.0), **far)
    ly = layer()
    ly.apply_area({"radius_nm": 20})
    assert emergencies(ly, **far)
    assert emergencies(layer(), **{**spot, "alt_baro": 17000}) and not emergencies(layer(), **{**spot, "alt_baro": 18500})


def test_no_limit_squawk_alarms_at_35000_and_the_default_does_not_and_it_is_on_the_map_either_way():
    high = dict(lat=41.00, lon=-73.66, alt_baro=35000, track=90.0)
    ly = layer()
    assert emergencies(ly, **high) == []
    assert [a["cs"] for a in ly._view()] == ["TEST1"]           # on the map at any altitude, inside the radius
    ly = layer()
    ly.apply_area({"watch_ceiling_ft": 0})
    assert len(emergencies(ly, **high)) == 1
    ly = layer()
    ly.apply_area({"watch_ceiling_ft": 40000})
    assert len(emergencies(ly, **high)) == 1


def test_a_bad_stored_value_is_the_default_and_import_refuses_it():
    ly = layer()
    ly.apply_area({"radius_nm": "x", "ceiling_ft": 99999})
    assert ly.radius_nm == 15.0 and ly.ceiling_ft == 6000.0
    c, ly = cad_with_layer()
    from sizeup.cad import settings as sm
    assert sm.AREA_SECTION in sm.PAGE_SECTION and "aircraft_area" in sm.__doc__
    doc = json.loads(json.dumps(c.settings.export()))
    doc["overrides"]["aircraft_area"] = {"radius_nm": 99}
    with pytest.raises(Exception, match="aircraft_area"):
        c.settings.post("import", {"action": "dry_run", "settings": doc})
    doc["overrides"]["aircraft_area"] = {"radius_nm": 22, "watch_ceiling_ft": 0}
    c.settings.post("import", {"action": "apply", "settings": doc})
    assert ly.radius_nm == 22.0 and ly.watch_ceiling_ft is None


def test_an_overhead_emergency_keeps_its_phase_label_and_the_tower_scope_and_the_page_know_the_phase():
    from sizeup import atc_scope
    from sizeup.cad import alarms
    from pathlib import Path
    ly = layer()
    ly.tracks.update(Snapshot(T, (plane(hex="abc125", flight="SMP46", lat=41.00, lon=-73.66, alt_baro=9000, track=90.0,
                                        squawk="7700"),)))
    assert ly._view() == [] and [a["cs"] for a in ly.overhead] == ["SMP46"]    # one message: only the grey mark
    ly.sos_on = {"abc125"}                                                     # confirmed
    v = ly._view()
    assert [a["cs"] for a in v] == ["SMP46"] and v[0]["phase"] == "overhead" and ly.overhead == []
    assert atc_scope.TOWER.fits({"dist": 5.0, "phase": "overhead"}) and atc_scope.planes_for("HPN Tower", v)
    assert alarms.PHASES["overhead"]
    js = (Path(A.__file__).parent / "web" / "static" / "aircraft.js").read_text()
    assert 'overhead: { token: "--dim", text: "Overhead"' in js
