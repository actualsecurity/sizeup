"""A rig's location from its signed-in device (GitHub #1285, sizeup/cad/rigs.py).

Invented people (@example.org) and made-up points near the firehouse the other map tests use."""

import json
import math
import threading
from pathlib import Path

import pytest

from sizeup import roadgraph
from sizeup.cad import mapview, rigs
from sizeup.cad.api import CadApi
from sizeup.cad.rigs import FixRefused, Sharing
from sizeup.cad.routes import SAVE_KEY, Routes
from sizeup.cad.service import Cad, Settings
from sizeup.cad.store import CadError
from sizeup.fence import FencedWrite
from sizeup.cad.settings import TierRefused

T0 = 1_791_400_000.0
RIG, RIG2 = "rig-tablet@example.org", "rig-two@example.org"
TAB, PHONE = "device-tablet", "device-phone"
CALL = (41.0000, -73.6700)


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


SLACK = rigs.EARLY_SLACK_S


@pytest.fixture(autouse=True)
def no_slack(monkeypatch):
    """These send a fix in the very second of a dispatch or a tap. The margin has tests of its own, at the end."""
    monkeypatch.setattr(rigs, "EARLY_SLACK_S", 0.0)


@pytest.fixture(autouse=True)
def seen_at_the_firehouse(monkeypatch):
    """These are the other rules: the phone counts as one already seen at the firehouse (test_rig_firehouse.py)."""
    monkeypatch.setattr(rigs.Rigs, "_arrive", lambda *a: True)
    monkeypatch.setattr(rigs.Rigs, "_counting", lambda *a: True)


def make(tmp_path=None, clock=None, on=True, tie=True, log=None):
    clock = clock or Clock()
    c = Cad(Settings(db=str(tmp_path / "cad.sqlite") if tmp_path else ""), log=log or (lambda m: None), clock=clock)
    if c.settings.known_member(RIG) is None:
        for code in ("E60", "E61", "L31"):
            c.unit_station(uid(c, code), {"station": "PCFD Headquarters"})
        add(c, "Rig Tablet", RIG)
        add(c, "Rig Two", RIG2)
        if tie:
            post(c, action="tie", id=person(c, RIG), unit="E60")
            c.rigs.choose_phone(RIG, TAB)
        if on:
            post(c, action="set", key="on", value=True)
    return c, clock


def add(c, name, email, role="dispatcher"):
    c.settings.post("users", {"action": "add", "name": name, "email": email, "role": role})


def person(c, email):
    return c.settings.known_member(email)["id"]


def post(c, **body):
    return c.settings.post("rig_location", {"operator": "Chief Sample", **body})


def uid(c, name):
    return next(u["id"] for u in c.store.units() if u["name"] == name)


def status_of(c, name):
    return next(u["status"] for u in c.store.units() if u["name"] == name)


def call(c, *units):
    inc = c.create({"type": "STRU", "address": "209 Westchester Ave", "lat": CALL[0], "lon": CALL[1], "operator": "x"})
    c.dispatch(inc["id"], {"unit_ids": [uid(c, u) for u in units], "operator": "x"})
    return inc


def fix(clock, north=0.0, east=0.0, age=0.0, **kw):
    """A made-up fix `north`, `east` metres from a point 600 m from the call."""
    return {"lat": 41.0050 + north / 111_000, "lon": -73.6700 + east / (111_000 * math.cos(math.radians(41))),
            "at": clock.t - age, **kw}


def refused(c, f, by=RIG):
    with pytest.raises(FixRefused) as e:
        c.rigs.take(f, by, TAB)
    assert not any(ch.isdigit() and "41." in e.value.message for ch in e.value.message)
    return e.value.code


def marker(c, name):
    return next((m for m in c.state()["map"]["markers"] if m["unit"] == name), None)


def clear_call(c, clock, inc, unit="E60", after=600):
    c.unit_status(uid(c, unit), {"status": "OL"})
    clock.t += after
    c.unit_status(uid(c, unit), {"status": "AV"})


# -- ties and the switch -------------------------------------------------------------------------------


def test_off_by_default_and_nothing_tied():
    c, clock = make(on=False, tie=False)
    assert c.rigs.unit_of(RIG) is None and c.rigs.sharing("E60") == Sharing(False, "off", None)
    assert refused(c, fix(clock)) == "not_tied"
    post(c, action="tie", id=person(c, RIG), unit="E60")
    c.rigs.choose_phone(RIG, TAB)
    call(c, "E60")
    assert c.rigs.unit_of(" Rig-Tablet@Example.org ") == "E60"
    assert c.rigs.sharing("E60").reason == "off" and refused(c, fix(clock)) == "not_sharing"


def test_one_person_a_unit_one_unit_a_person_audited():
    c, _ = make()
    with pytest.raises(CadError, match="tied to Rig Tablet"):
        post(c, action="tie", id=person(c, RIG2), unit="E60")
    post(c, action="tie", id=person(c, RIG), unit="E61")       # moved, never two
    assert c.rigs.ties() == {"E61": RIG}
    post(c, action="untie", id=person(c, RIG))
    assert c.rigs.ties() == {}
    log = [(a["operator"], a["key"], a["old"], a["new"])
           for a in reversed(c.settings.audit_log("users")) if "(rig location)" in a["key"] or "rig_location" in a["key"]]
    who = "Rig Tablet (rig location)"
    assert log == [("Chief Sample", who, "", "E60"), ("Chief Sample", "rig_location/on", "off", "on"),
                   ("Chief Sample", who, "E60", "E61"), ("Chief Sample", who, "E61", "")]


def test_who_may_tie():
    c, _ = make()
    add(c, "Site Owner", "owner@example.org", "platform_admin")
    for actor in ("dispatcher", "viewer"):
        with pytest.raises(TierRefused):
            c.settings.post("rig_location", {"action": "set", "key": "on", "value": False}, True, actor)
    with pytest.raises(TierRefused):
        c.settings.post("rig_location", {"action": "tie", "id": person(c, "owner@example.org"), "unit": "E61"},
                        True, "app_admin")
    c.settings.post("rig_location", {"action": "tie", "id": person(c, RIG2), "unit": "E61"}, True, "app_admin")
    with pytest.raises(CadError):
        post(c, action="tie", id=person(c, RIG2), unit="NOPE")
    c.settings.post("users", {"action": "add", "name": "No Sign In"})
    nid = next(o["id"] for o in c.settings.operators() if o["name"] == "No Sign In")
    with pytest.raises(CadError, match="sign-in"):
        post(c, action="tie", id=nid, unit="L31")


# -- sharing -------------------------------------------------------------------------------------------


def test_sharing_follows_the_call_and_never_moves_a_status():
    c, clock = make()
    assert c.rigs.sharing("E60").reason == "not_on_call" and refused(c, fix(clock)) == "not_sharing"
    inc = call(c, "E60")
    for code in ("DP", "RS", "OL"):
        if code != "DP":
            c.unit_status(uid(c, "E60"), {"status": code})
        clock.t += 5
        s = c.rigs.sharing("E60")
        assert (s.on, s.reason) == (True, "on_call")
        c.rigs.take(fix(clock), RIG, TAB)
        assert status_of(c, "E60") == code                     # a fix never moves a status
    c.unit_status(uid(c, "E60"), {"status": "AV"})
    clock.t += 5
    s = c.rigs.sharing("E60")
    assert (s.on, s.reason) == (True, "returning") and s.until > clock.t
    c.rigs.take(fix(clock), RIG, TAB)
    assert marker(c, "E60")["place"] == "position"
    clock.t += 30                      # (AQ set with the release itself is still the way home: mapview, #453)
    c.unit_status(uid(c, "E60"), {"status": "AQ"})
    assert c.rigs.sharing("E60") == Sharing(False, "in_quarters", None)
    assert c.positions() == {} and marker(c, "E60")["place"] == "station" and inc


def test_returning_ends_by_itself():
    c, clock = make()
    inc = call(c, "E60")
    clear_call(c, clock, inc)
    cleared = clock.t
    s = c.rigs.sharing("E60")
    assert s.reason == "returning" and s.until - cleared < 600     # the drive home + the margin
    clock.t = s.until - 2
    c.rigs.take(fix(clock), RIG, TAB)
    assert "E60" in c.positions()
    clock.t = s.until + 1
    assert c.rigs.sharing("E60").reason == "not_on_call"
    assert c.positions() == {} and c.rigs._held == {} and refused(c, fix(clock)) == "not_sharing"


def test_returning_hard_maximum(monkeypatch):
    monkeypatch.setattr("sizeup.cad.eta.return_window_s", lambda *a: 10 * 3600.0)
    c, clock = make()
    inc = call(c, "E60")
    clear_call(c, clock, inc)
    assert c.rigs.sharing("E60").until == clock.t + rigs.RETURN_MAX_S
    clock.t += rigs.RETURN_MAX_S + 1
    assert not c.rigs.sharing("E60").on


def test_an_unclosed_call_stops_sharing():
    c, clock = make()
    call(c, "E60")
    start = clock.t
    assert c.rigs.sharing("E60").until == start + rigs.ON_CALL_MAX_S
    clock.t = start + rigs.ON_CALL_MAX_S - 10
    c.rigs.take(fix(clock), RIG, TAB)
    clock.t = start + rigs.ON_CALL_MAX_S + 1
    assert c.rigs.sharing("E60") == Sharing(False, "not_on_call", None)
    assert c.positions() == {}


def test_out_of_service_does_not_share():
    c, clock = make()
    call(c, "E60")
    c.unit_status(uid(c, "E60"), {"status": "OS", "note": "pump"})
    assert not c.rigs.sharing("E60").on


# -- gone at once --------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["untie", "retie", "deactivate", "email", "switch", "forget", "fenced", "import"])
def test_the_fix_goes_at_once(how):
    c, clock = make()
    call(c, "E60")
    c.rigs.take(fix(clock), RIG, TAB)
    assert marker(c, "E60")["place"] == "position"
    oid = person(c, RIG)
    if how == "untie":
        post(c, action="untie", id=oid)
    elif how == "retie":
        post(c, action="untie", id=oid)
        post(c, action="tie", id=person(c, RIG2), unit="E60")
    elif how == "deactivate":
        c.settings.post("users", {"action": "deactivate", "id": oid})
    elif how == "email":
        c.settings.post("users", {"action": "edit", "id": oid, "email": "other@example.org"})
    elif how == "switch":
        post(c, action="set", key="on", value=False)
    elif how == "forget":
        c.rigs.forget(RIG)
    elif how == "fenced":
        c.rigs.cad.__class__.may_write.fset(c, lambda: False)
    elif how == "import":
        doc = c.settings.export()
        next(o for o in doc["operators"] if o["email"] == RIG)["active"] = False
        c.settings.post("import", {"action": "apply", "settings": doc})
    assert c.positions() == {}
    assert marker(c, "E60")["place"] != "position"
    assert c.locations()["E60"]["where"] != "position"
    if how in ("deactivate", "email", "import"):               # the tie too, and not restored by itself
        assert c.rigs.ties() == {}
        assert "E60" not in post(c, action="set", key="on", value=True)["rig_location"]["ties"].values()


def test_a_standby_hub_takes_nothing():
    c, clock = make()
    call(c, "E60")
    c.may_write = lambda: False
    assert refused(c, fix(clock)) == "not_sharing" and c.positions() == {}


def test_a_restart_forgets_fixes_and_keeps_ties(tmp_path):
    c, clock = make(tmp_path)
    call(c, "E60")
    c.rigs.take(fix(clock), RIG, TAB)
    c2, _ = make(tmp_path, clock)
    assert c2.positions() == {} and c2.rigs.unit_of(RIG) == "E60" and c2.rigs.enabled()
    assert marker(c2, "E60")["place"] == "station" and c2.locations()["E60"]["where"] == "station"


# -- what a fix may be ---------------------------------------------------------------------------------


def test_refusals():
    c, clock = make()
    call(c, "E60")
    assert refused(c, fix(clock), "stranger@example.org") == "not_tied"
    assert refused(c, fix(clock, unit="E61")) == "wrong_unit"
    for bad in (None, {}, dict(fix(clock), lat=200), dict(fix(clock), lat="41"), dict(fix(clock), at=clock.t * 1000),
                fix(clock, accuracy=-1), fix(clock, lat_=0) | {"lon": float("nan")}):
        assert refused(c, bad) == "bad_fix", bad
    assert refused(c, fix(clock, accuracy=rigs.MAX_ACCURACY_M + 1)) == "inaccurate"
    kept = c.rigs.take(fix(clock, unit="E60", accuracy=10, heading=-1, speed=-1), RIG, TAB)
    assert "heading" not in kept and "speed" not in kept and kept["source"] == "rig-login"
    assert "accuracy" not in c.positions()["E60"]


def test_a_wrong_clock_on_the_phone():
    c, clock = make()
    call(c, "E60")
    assert refused(c, fix(clock, age=-120)) == "from_the_future"       # phone 2 min ahead
    assert refused(c, fix(clock, age=400)) == "too_old"                # phone far behind
    assert c.rigs.take(fix(clock, age=-45), RIG, TAB)["at"] == clock.t      # a little ahead: never fresher than now
    clock.t += 5
    assert refused(c, fix(clock, age=30)) == "too_old"                 # older than the one here


def test_too_often_is_by_arrival_and_late_fixes_are_fine():
    c, clock = make()
    call(c, "E60")
    c.rigs.take(fix(clock), RIG, TAB)
    clock.t += 1
    assert refused(c, fix(clock)) == "too_often"
    clock.t += 90                                    # a dead spot, then the newest of the queued fixes, 40 s old
    c.rigs.take(fix(clock, north=300, age=40), RIG, TAB)
    clock.t += 1
    assert refused(c, fix(clock, north=300)) == "too_often"      # whatever its own time says
    clock.t += 1.5
    c.rigs.take(fix(clock, north=300), RIG, TAB)


def test_a_jump_is_refused_and_one_bad_fix_does_not_lock_out():
    c, clock = make()
    call(c, "E60")
    c.rigs.take(fix(clock), RIG, TAB)
    clock.t += 5
    assert refused(c, fix(clock, north=20_000)) == "bad_fix"
    clock.t += 5
    c.rigs.take(fix(clock, north=50), RIG, TAB)                   # the next good one is taken
    # ... and when the FIRST one kept was the wild one: two that agree replace it
    c.rigs.forget(RIG)
    clock.t += 5
    c.rigs.take(fix(clock, north=20_000), RIG, TAB)
    clock.t += 5
    assert refused(c, fix(clock)) == "bad_fix"
    clock.t += 5
    c.rigs.take(fix(clock, north=40), RIG, TAB)
    assert c.positions()["E60"]["lat"] < 41.01


def test_reported_in_quarters_ends_the_trip_home_for_good():
    c, clock = make()
    inc = call(c, "E60")
    clear_call(c, clock, inc)
    clock.t += 30
    c.unit_status(uid(c, "E60"), {"status": "AQ"})
    clock.t += 60
    c.unit_status(uid(c, "E60"), {"status": "AV"})          # a drill, a correction
    assert not c.rigs.sharing("E60").on and refused(c, fix(clock)) == "not_sharing"


def test_a_device_revoked_while_its_fix_is_checked(monkeypatch):
    c, clock = make()
    call(c, "E60")
    clean = c.rigs._clean

    def revoked(*a):
        c.rigs.forget(RIG)
        return clean(*a)

    monkeypatch.setattr(c.rigs, "_clean", revoked)
    assert refused(c, fix(clock)) == "not_sharing" and c.positions() == {}


def test_the_alert_settings_unit_list_still_answers():
    c, _ = make()
    code, body, _ = CadApi(c).get("/api/cad/rigs", "")
    assert code == 200 and "E60" in [u["name"] for u in json.loads(body)["units"]]


# -- sources -------------------------------------------------------------------------------------------


def test_two_sources():
    c, clock = make()
    call(c, "E60")
    c.rigs.take(fix(clock), RIG, TAB)
    vendor = dict(fix(clock, north=100, age=20), unit="E60", source="avl-vendor")
    c._feed_position(vendor)
    assert c.positions()["E60"]["source"] == "avl-vendor"      # above the sign-in's, though older
    clock.t += 50                                              # the vendor's now stale
    c.rigs.take(fix(clock), RIG, TAB)
    assert c.positions()["E60"]["source"] == "rig-login"       # a fresh fix over a stale one
    c._feed_position(dict(fix(clock, north=100), unit="E60", source="avl-vendor"))
    c._feed_position(dict(fix(clock, north=100, age=1), unit="E60", source="other-feed"))
    assert c.positions()["E60"]["source"] == "avl-vendor"      # same rank: the newest
    post(c, action="set", key="on", value=False)
    clock.t += mapview.POSITION_MAX_AGE_S + 1
    assert c.positions() == {} and c.rigs._held == {}
    with pytest.raises(ValueError):
        c.rigs.put("E60", {"source": "rig-login"})


# -- the maps and the recommendation -------------------------------------------------------------------


def test_moving_fixes_live_stale_expired_and_the_others_estimated():
    c, clock = make()
    call(c, "E60", "E61")
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    c.unit_status(uid(c, "E61"), {"status": "RS"})
    seen = []
    for k in range(4):
        clock.t += 5
        c.rigs.take(fix(clock, north=-40 * k, speed=8, heading=180), RIG, TAB)
        m = marker(c, "E60")
        assert (m["place"], m["stale"], m["source"], m["at"]) == ("position", False, "rig-login", clock.t)
        assert "age" not in m
        seen.append(m["lat"])
    assert seen == sorted(seen, reverse=True)
    assert marker(c, "E61")["place"] == "station"                        # the other: estimated, as before
    loc = c.locations()
    assert (loc["E60"]["where"], loc["E60"]["at"], loc["E60"]["source"]) == ("position", clock.t, "rig-login")
    assert loc["E61"]["where"] == "station" and "at" not in loc["E61"]
    # not on the unit list (it would be sent to every page again with each fix)
    assert all("position" not in u for u in c.state()["units"])
    clock.t += mapview.POSITION_STALE_S + 1
    assert marker(c, "E60")["stale"] is True
    assert c.locations()["E60"]["where"] == "station"                    # quiet: the recommendation estimates
    clock.t += mapview.POSITION_MAX_AGE_S
    assert marker(c, "E60")["place"] == "station" and c.positions() == {}


def test_recommendation_with_one_rig_live():
    c, clock = make()
    inc = call(c, "E60")
    clear_call(c, clock, inc)
    c.unit_status(uid(c, "E61"), {"status": "AV"})
    c.rigs.take(fix(clock, north=-500), RIG, TAB)                            # E60: beside the next call
    nxt = c.create({"type": "STRU", "address": "1 Test St", "lat": 41.0005, "lon": -73.6700, "operator": "x"})
    units = {u["name"]: u for u in c.recommend(nxt["id"], {})["units"]}
    assert "live position" in units["E60"]["reason"] and "live" not in units.get("E61", {}).get("reason", "")


def test_no_trail_no_trip_and_no_coordinate_kept(tmp_path):
    logs = []
    c, clock = make(tmp_path, log=logs.append)
    store = c.store
    c.routes = Routes(lambda: None, lambda: c.eta, firehouses=lambda: c.firehouses, clock=clock, log=logs.append,
                      persist=(lambda: store.meta_get(SAVE_KEY), lambda v: store.meta_put(SAVE_KEY, v)))
    inc = call(c, "E60")
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    for k in range(3):
        clock.t += 5
        c.rigs.take({"lat": 41.0087654 + k * 1e-4, "lon": -73.6654321, "at": clock.t}, RIG, TAB)
        st = c.state()
        assert st["map"]["trails"] == {}
        line = next(r for r in st["map"]["routes"] if r["unit"] == "E60") if st["map"]["routes"] else None
        assert line is None or line["coords"][0][0] == -73.6654321       # a line starts at the live fix
    assert "E60" not in c.routes.fixes
    c.unit_status(uid(c, "E60"), {"status": "OL"})
    clock.t += 5
    c.unit_status(uid(c, "E60"), {"status": "AV"})
    c.state()
    clock.t += 30
    c.unit_status(uid(c, "E60"), {"status": "AQ"})
    st = c.state()
    assert "73.66543" not in json.dumps(st["map"]) and inc
    dump = "\n".join(store.db.iterdump())
    for text in (dump, "\n".join(logs), json.dumps(c.settings.export()), json.dumps(c.settings.audit_log())):
        assert "73.66543" not in text and "41.00876" not in text and "41.00886" not in text


def test_the_page_data_and_api(tmp_path):
    c, _ = make()
    page = CadApi(c).get("/api/cad/settings", "")
    body = json.loads(page[1])["rig_location"]
    assert body["on"] is True and body["ties"] == {str(person(c, RIG)): "E60"} and "E60" in body["units"]


# -- in quarters by where the device is ----------------------------------------------------------------

HOME = [-73.66692, 41.00253]          # PCFD Headquarters


def home_fix(clock, **kw):
    return {"lat": HOME[1], "lon": HOME[0], "at": clock.t, **kw}


def test_driving_home_after_the_county_said_in_quarters_ends_at_the_station():
    c, clock = make()
    inc = call(c, "E60")
    c.unit_status(uid(c, "E60"), {"status": "OL"})
    clock.t += 600
    c.unit_status(uid(c, "E60"), {"status": "AQ"})                 # the county's release: in quarters, at once
    assert c.rigs.sharing("E60").reason == "returning" and inc
    for north in (-100, -200):                                     # driving home
        clock.t += 10
        c.rigs.take(fix(clock, north=north), RIG, TAB)
    clock.t += 30
    c.rigs.take(home_fix(clock), RIG, TAB)                              # one fix there: not yet
    assert c.rigs.sharing("E60").on
    clock.t += 5
    c.rigs.take(fix(clock, north=-280, east=-150), RIG, TAB)            # ... and not in a row
    clock.t += 5
    c.rigs.take(home_fix(clock), RIG, TAB)
    assert c.rigs.sharing("E60").on
    clock.t += 5
    assert refused(c, home_fix(clock)) == "not_sharing"            # two in a row: in quarters
    assert c.rigs.sharing("E60") == Sharing(False, "in_quarters", None) and c.positions() == {}
    assert marker(c, "E60")["place"] == "station"                  # not back on the estimated way home
    assert c.locations()["E60"]["where"] == "station"
    clock.t += 5
    assert refused(c, home_fix(clock)) == "not_sharing"


def test_at_the_station_on_the_way_to_a_call_or_on_a_call_there_still_shares():
    c, clock = make()
    call(c, "E60")
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    for _ in range(4):
        clock.t += 5
        c.rigs.take(home_fix(clock), RIG, TAB)
    assert c.rigs.sharing("E60").reason == "on_call"
    at_house = c.create({"type": "STRU", "address": "2 Test St", "lat": HOME[1], "lon": HOME[0], "operator": "x"})
    c2, clock2 = make()
    inc = c2.create({"type": "STRU", "address": "2 Test St", "lat": HOME[1], "lon": HOME[0], "operator": "x"})
    c2.dispatch(inc["id"], {"unit_ids": [uid(c2, "E60")], "operator": "x"})
    c2.unit_status(uid(c2, "E60"), {"status": "OL"})
    for _ in range(4):
        clock2.t += 5
        c2.rigs.take(home_fix(clock2), RIG, TAB)
    assert c2.rigs.sharing("E60").reason == "on_call" and at_house


def test_no_home_station_keeps_the_time_cap():
    c, clock = make()
    c.unit_station(uid(c, "E60"), {"station": ""})
    inc = call(c, "E60")
    clear_call(c, clock, inc)
    for _ in range(3):
        clock.t += 5
        c.rigs.take(home_fix(clock), RIG, TAB)
    assert c.rigs.sharing("E60").reason == "returning"


# -- routes on a road graph (made-up streets) ----------------------------------------------------------


def test_the_route_starts_at_the_fix_and_stays_there_when_the_fix_ages_out(tmp_path):
    from tests.test_rig_routes import Ways

    w = Ways()
    west, east = -73.6800, -73.6600
    for lat in (41.0000, 41.0050):                       # two streets: the call's and the rig's
        w.add([[west, lat], [-73.6700, lat], [HOME[0], lat], [east, lat]], name=f"Test Street {lat}")
    for lon in (west, -73.6700, HOME[0], east):
        w.add([[lon, 41.0000], [lon, 41.00253], [lon, 41.0050]], name=f"Test Avenue {lon}")
    graph = w.graph()
    assert isinstance(graph, roadgraph.Graph)
    c, clock = make(tmp_path)
    store = c.store
    c.routes = Routes(lambda: graph, lambda: c.eta, firehouses=lambda: c.firehouses, clock=clock, log=lambda m: None,
                      persist=(lambda: store.meta_get(SAVE_KEY), lambda v: store.meta_put(SAVE_KEY, v)),
                      keep=lambda u, at=None: c.rigs.keep(u, at))
    call(c, "E60")
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    here = [-73.6765432, 41.0050]                        # far from the station, on the north street

    def route():
        return next(r for r in c.state()["map"]["routes"] if r["unit"] == "E60")

    def near_fix(p):
        return abs(p[0] - here[0]) < 2e-4 and abs(p[1] - here[1]) < 2e-4

    c.rigs.take({"lat": here[1], "lon": here[0], "at": clock.t}, RIG, TAB)
    assert route()["from"] == "fix" and near_fix(route()["coords"][0])
    clock.t += mapview.POSITION_STALE_S + 30             # stale: still at the fix
    assert marker(c, "E60")["stale"] and near_fix(route()["coords"][0])
    clock.t += mapview.POSITION_MAX_AGE_S                # aged out: estimated on from there, not from the station
    m = marker(c, "E60")
    assert m["place"] == "enroute" and near_fix([m["lon"], m["lat"]]) and near_fix(route()["coords"][0])
    clock.t += 5
    assert near_fix(route()["coords"][0])
    dump = "\n".join(store.db.iterdump())
    assert "73.6765" not in dump
    c.rigs.choose_phone(RIG, PHONE)                      # another phone stands in: the first one's place is gone
    assert not near_fix(route()["coords"][0]) and c.routes.private == {}
    c.rigs.choose_phone(RIG, TAB)
    c.rigs.take({"lat": here[1], "lon": here[0], "at": clock.t}, RIG, TAB)
    assert near_fix(route()["coords"][0])
    post(c, action="set", key="on", value=False)         # no longer shared: what came from the fix goes at once
    assert marker(c, "E60")["place"] == "station" and not near_fix(route()["coords"][0])
    assert c.routes.private == {}


# -- the one chosen phone ------------------------------------------------------------------------------


def said(c, code, fn, *a):
    with pytest.raises(FixRefused) as e:
        fn(*a)
    assert e.value.code == code


def sharing_call(tmp_path=None):
    c, clock = make(tmp_path)
    call(c, "E60")
    c.rigs.take(fix(clock), RIG, TAB)
    clock.t += 5
    return c, clock


def test_two_phones_on_one_login():
    c, clock = sharing_call()
    for _ in range(40):                      # however long the chosen one is quiet, the other never takes over
        clock.t += 30
        said(c, "other_phone", c.rigs.take, fix(clock, north=3000), RIG, PHONE)
    assert c.rigs.phone_of("E60") == TAB and c.positions() == {}
    said(c, "other_phone", c.rigs.not_in_rig, RIG, PHONE)
    c.rigs.take(fix(clock), RIG, TAB)
    c.rigs.choose_phone(RIG, PHONE)          # the deliberate tap: it takes over, the old place goes
    assert c.rigs.phone_of("E60") == PHONE and c.positions() == {} and c.rigs.keep("E60").endswith(PHONE)
    said(c, "other_phone", c.rigs.take, fix(clock), RIG, TAB)
    clock.t += 5
    c.rigs.take(fix(clock, north=3000), RIG, PHONE)          # no jump against the other phone's place
    said(c, "not_tied", c.rigs.choose_phone, "stranger@example.org", TAB)
    log = [(a["key"], a["old"], a["new"]) for a in c.settings.audit_log("users")]
    assert ("Rig Tablet (rig phone)", "chosen", "another phone") in log
    assert not any(TAB in str(a) or PHONE in str(a) for a in c.settings.audit_log())
    assert TAB not in json.dumps(c.settings.export()) + json.dumps(c.settings.page())


def test_no_phone_chosen():
    c, clock = make()
    call(c, "E60")
    post(c, action="clear_phone", id=person(c, RIG))
    said(c, "no_phone", c.rigs.take, fix(clock), RIG, TAB)
    said(c, "no_phone", c.rigs.not_in_rig, RIG, TAB)
    assert c.rigs.phone_of("E60") is None and c.rigs.sharing("E60").on and c.rigs.keep("E60") is None


def test_only_the_chosen_phone_signing_out_frees_the_choice():
    c, clock = sharing_call()
    c.rigs.free_phone(RIG, PHONE)            # their other phone signs out: nothing moves
    assert c.rigs.phone_of("E60") == TAB and "E60" in c.positions()
    c.rigs.free_phone(RIG, TAB)
    assert c.rigs.phone_of("E60") is None and c.positions() == {}
    said(c, "no_phone", c.rigs.take, fix(clock), RIG, TAB)


@pytest.mark.parametrize("how", ["clear", "untie", "retie", "deactivate", "email"])
def test_changing_the_tie_clears_the_choice(how):
    c, clock = sharing_call()
    oid = person(c, RIG)
    if how == "clear":
        post(c, action="clear_phone", id=oid)
    elif how == "untie":
        post(c, action="untie", id=oid)
        post(c, action="tie", id=oid, unit="E60")
    elif how == "retie":
        post(c, action="tie", id=oid, unit="E61")
    elif how == "deactivate":
        c.settings.post("users", {"action": "deactivate", "id": oid})
        c.settings.post("users", {"action": "activate", "id": oid})
    else:
        c.settings.post("users", {"action": "edit", "id": oid, "email": "other@example.org"})
    assert c.store.one("SELECT rig_phone FROM operators WHERE id = ?", (oid,))["rig_phone"] == ""
    assert c.positions() == {}


def test_not_in_rig_lasts_until_another_call(tmp_path):
    c, clock = sharing_call(tmp_path)
    first = c.store.units()
    c.rigs.not_in_rig(RIG, TAB)
    assert c.rigs.sharing("E60") == Sharing(False, "not_in_rig", None) and c.positions() == {} and first
    assert refused(c, fix(clock)) == "not_sharing"
    c2, _ = make(tmp_path, clock)                                  # a hub restart: still off
    assert c2.rigs.sharing("E60").reason == "not_in_rig" and c2.rigs.phone_of("E60") == TAB
    c2.unit_status(uid(c2, "E60"), {"status": "OL"})
    clock.t += 60
    c2.unit_status(uid(c2, "E60"), {"status": "AV"})               # ... the way back from that call too
    assert c2.rigs.sharing("E60").reason == "not_in_rig"
    clock.t += 60
    call(c2, "E60")                                                # another call
    assert c2.rigs.sharing("E60").reason == "on_call"
    c2.rigs.take(fix(clock), RIG, TAB)
    assert "E60" in c2.positions()


def test_choosing_again_undoes_not_in_rig():
    c, clock = sharing_call()
    c.rigs.not_in_rig(RIG, TAB)
    c.rigs.choose_phone(RIG, TAB)
    assert c.rigs.sharing("E60").reason == "on_call"
    c.rigs.take(fix(clock), RIG, TAB)
    assert "E60" in c.positions()


def test_restart_keeps_the_choice_in_each_state(tmp_path):
    c, clock = make(tmp_path, tie=False)
    post(c, action="tie", id=person(c, RIG), unit="E60")
    assert make(tmp_path, clock)[0].rigs.phone_of("E60") is None
    c.rigs.choose_phone(RIG, TAB)
    assert make(tmp_path, clock)[0].rigs.phone_of("E60") == TAB
    c.rigs.free_phone(RIG, TAB)
    assert make(tmp_path, clock)[0].rigs.phone_of("E60") is None


def test_a_standby_hub_changes_no_choice():
    c, clock = sharing_call()
    c.may_write = lambda: False
    for fn, device in ((c.rigs.choose_phone, PHONE), (c.rigs.free_phone, TAB), (c.rigs.not_in_rig, TAB)):
        with pytest.raises(FencedWrite):
            fn(RIG, device)
    assert c.rigs.phone_of("E60") == TAB and c.positions() == {}
    assert refused(c, fix(clock)) == "not_sharing"


def test_the_revoke_hook_is_free_phone():
    src = (Path(__file__).resolve().parent.parent / "sizeup/api/v1/wire.py").read_text()
    assert "cad.rigs.free_phone(" in src and "cad.rigs.forget(" not in src


def test_a_duplicate_call_folded_together_stays_not_in_rig():
    c, clock = sharing_call()
    c.rigs.not_in_rig(RIG, TAB)
    other = c.create({"type": "STRU", "address": "209 Westchester Ave", "lat": CALL[0], "lon": CALL[1], "operator": "x"})
    with c.store.tx() as db:                       # the feed folds the duplicate: the assignment moves, its id stays
        db.execute("UPDATE assignments SET incident_id = ? WHERE cleared_at IS NULL", (other["id"],))
    assert c.rigs.sharing("E60").reason == "not_in_rig"


def test_a_trip_ended_at_home_stays_ended_after_a_restart(tmp_path):
    c, clock = make(tmp_path)
    inc = call(c, "E60")
    clear_call(c, clock, inc)
    c.rigs.take(home_fix(clock), RIG, TAB)
    clock.t += 5
    assert refused(c, home_fix(clock)) == "not_sharing"
    c2, _ = make(tmp_path, clock)
    assert c2.rigs.sharing("E60").reason == "in_quarters" and c2.locations()["E60"]["where"] == "station"
    assert refused(c2, fix(clock)) == "not_sharing"


@pytest.mark.parametrize("how", ["switch", "phone", "not_in_rig", "standby", "race"])
def test_nothing_from_a_fix_comes_back(how, monkeypatch):
    c, clock = make()
    c.routes = Routes(lambda: None, lambda: c.eta, firehouses=lambda: c.firehouses, clock=clock, log=lambda m: None,
                      keep=lambda u, at=None: c.rigs.keep(u, at))
    call(c, "E60")
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    c.rigs.take({"lat": 41.0050, "lon": -73.6765432, "at": clock.t}, RIG, TAB)
    with monkeypatch.context() as mp:
        if how == "race":                          # another phone chosen between the positions read and the routes
            real = c.routes.for_map
            mp.setattr(c.routes, "for_map", lambda *a, **k: (c.rigs.choose_phone(RIG, PHONE), real(*a, **k))[1])
        c.state()
    clock.t += mapview.POSITION_MAX_AGE_S + 1      # (no build while it is off: nobody looking)
    if how == "switch":
        post(c, action="set", key="on", value=False)
        post(c, action="set", key="on", value=True)
    elif how == "phone":
        post(c, action="clear_phone", id=person(c, RIG))
        c.rigs.choose_phone(RIG, TAB)
    elif how == "not_in_rig":
        c.rigs.not_in_rig(RIG, TAB)
        call(c, "E60")
        c.unit_status(uid(c, "E60"), {"status": "RS"})
    elif how == "standby":
        c.may_write = lambda: False
    assert abs(marker(c, "E60")["lon"] - -73.6765432) > 1e-4 and c.routes.private == {}


# -- the page ------------------------------------------------------------------------------------------


def test_tie_and_remove_on_the_users_page(tmp_path):
    sync = pytest.importorskip("playwright.sync_api")
    from sizeup.web.server import WebServer

    c, _ = make(tmp_path, on=False, tie=False)
    ws = WebServer("127.0.0.1", 0, {"timezone": "America/New_York"}, lambda: {"time": 0}, lambda cid: None, cad=CadApi(c))
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    try:
        with sync.sync_playwright() as p:
            browser = p.chromium.launch(args=["--disable-audio-output"])
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{ws.httpd.server_address[1]}/cad#settings/app/users/people")
            box = page.get_by_label("Rig location")
            box.wait_for()
            page.locator("#operator-pick").select_option("Rig Two")    # who is at the console
            oid = person(c, RIG)
            page.evaluate(f"location.hash = '#settings/app/users/{oid}'")
            page.get_by_role("textbox", name="Name").wait_for()
            assert page.locator(".s-rig").count() == 0          # off and nothing tied: no rig card
            page.evaluate("location.hash = '#settings/app/users/people'")
            box.click()
            page.wait_for_function("S.data.rig_location.on")
            page.evaluate(f"location.hash = '#settings/app/users/{oid}'")
            line = page.locator("#s-rig-line")
            page.get_by_label("Rig", exact=True).select_option("E60")
            page.get_by_role("button", name="Remove rig").wait_for()
            assert c.rigs.ties() == {"E60": RIG}
            line.get_by_text("It is chosen on the phone.").wait_for()
            c.rigs.choose_phone(RIG, TAB)
            line.get_by_text("Rig phone chosen").wait_for()
            page.get_by_role("button", name="Clear phone").click()
            line.get_by_text("It is chosen on the phone.").wait_for()
            assert c.rigs.phone_of("E60") is None
            page.get_by_role("button", name="Remove rig").click()
            page.get_by_role("button", name="Remove rig").wait_for(state="detached")
            assert c.rigs.ties() == {}
            browser.close()
    finally:
        ws.shutdown()


# -- cancelled or cleared before it arrived (from being put on a call until back in quarters) -----------


def cancelled(c, clock, unit="E60", code="CN", after=60):
    """Put on a call, responding, cancelled en route."""
    inc = call(c, unit)
    c.unit_status(uid(c, unit), {"status": "RS"})
    clock.t += after
    c.unit_status(uid(c, unit), {"status": code})
    assert c.store.q("SELECT 1 AS x FROM assignments WHERE cleared_at IS NULL") == []
    return inc


def test_a_cancelled_rig_shares_on_its_way_back():
    c, clock = make()
    cancelled(c, clock)
    cleared = clock.t
    assert c.rigs.sharing("E60") == Sharing(True, "returning", cleared + rigs.RETURN_MAX_S)
    # without a fix: placed by today's rule, never estimated from a call it didn't reach
    assert marker(c, "E60")["place"] == "station" and c.locations()["E60"]["where"] == "station"
    clock.t += 30
    c.rigs.take(fix(clock), RIG, TAB)
    assert marker(c, "E60")["place"] == "position" and c.locations()["E60"]["where"] == "position"
    nxt = c.create({"type": "STRU", "address": "1 Test St", "lat": 41.0051, "lon": -73.6700, "operator": "x"})
    units = {u["name"]: u for u in c.recommend(nxt["id"], {})["units"]}
    assert "live position" in units["E60"]["reason"]
    clock.t = cleared + rigs.RETURN_MAX_S + 1
    assert not c.rigs.sharing("E60").on and c.positions() == {}


def test_a_cancelled_rigs_fix_going_stale_on_the_way_back():
    c, clock = make()
    cancelled(c, clock)
    c.rigs.take(fix(clock), RIG, TAB)
    clock.t += mapview.POSITION_STALE_S + 1
    assert marker(c, "E60")["stale"] is True and c.locations()["E60"]["where"] == "station"
    clock.t += mapview.POSITION_MAX_AGE_S
    assert marker(c, "E60")["place"] == "station" and c.locations()["E60"]["where"] == "station"
    assert c.rigs.sharing("E60").reason == "returning"
    c.rigs.take(fix(clock), RIG, TAB)
    assert marker(c, "E60")["place"] == "position"


def test_a_cancel_while_still_at_the_station_ends_with_two_fixes():
    c, clock = make()
    cancelled(c, clock, after=5)
    c.rigs.take(home_fix(clock), RIG, TAB)
    clock.t += 5
    assert refused(c, home_fix(clock)) == "not_sharing"
    assert c.rigs.sharing("E60") == Sharing(False, "in_quarters", None) and c.positions() == {}


def test_cancelled_then_in_quarters():
    c, clock = make()
    cancelled(c, clock)
    clock.t += 30
    c.unit_status(uid(c, "E60"), {"status": "AQ"})
    assert c.rigs.sharing("E60").reason == "in_quarters"


def test_cancelled_then_put_on_another_call():
    c, clock = make()
    cancelled(c, clock)
    c.rigs.take(fix(clock), RIG, TAB)
    clock.t += 30
    call(c, "E60")
    assert c.rigs.sharing("E60").reason == "on_call" and "E60" in c.positions()
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    c.unit_status(uid(c, "E60"), {"status": "CN"})
    assert c.rigs.sharing("E60") == Sharing(True, "returning", clock.t + rigs.RETURN_MAX_S)


def test_a_cancelled_rig_after_a_restart(tmp_path):
    c, clock = make(tmp_path)
    cancelled(c, clock)
    until = c.rigs.sharing("E60").until
    c2, _ = make(tmp_path, clock)
    assert c2.rigs.sharing("E60") == Sharing(True, "returning", until) and c2.positions() == {}
    c2.rigs.take(fix(clock), RIG, TAB)
    assert "E60" in c2.positions()


def test_cleared_before_arriving_and_from_a_call_with_no_map_point():
    c, clock = make()
    call(c, "E60")
    clock.t += 30 + rigs.TAKEN_BACK_S
    c.unit_status(uid(c, "E60"), {"status": "AV"})                   # cleared; nobody ever set it responding
    assert c.rigs.sharing("E60").until == clock.t + rigs.RETURN_MAX_S
    c2, clock2 = make()
    inc = c2.create({"type": "STRU", "address": "Nowhere in particular", "operator": "x"})
    c2.dispatch(inc["id"], {"unit_ids": [uid(c2, "E60")], "operator": "x"})
    clear_call(c2, clock2, inc)                                       # reached, but no drive home to estimate
    assert c2.rigs.sharing("E60") == Sharing(True, "returning", clock2.t + rigs.RETURN_MAX_S)


# -- the review of the cancelled-rig rule -------------------------------------------------------------------------


def test_a_call_closed_long_after_does_not_start_sharing_again():
    """Its share ended by itself; whoever closes the forgotten call hours later must not switch the phone back on."""
    c, clock = make()
    call(c, "E60")
    clock.t += 16 * 3600
    assert not c.rigs.sharing("E60").on
    c.unit_status(uid(c, "E60"), {"status": "AV"})
    assert c.rigs.sharing("E60") == Sharing(False, "not_on_call", None) and refused(c, fix(clock)) == "not_sharing"


@pytest.mark.parametrize("responding, on", [(False, False), (True, True)])
def test_a_unit_put_on_a_call_by_mistake_has_no_way_back(responding, on):
    c, clock = make()
    call(c, "E60")
    clock.t += 5
    if responding:
        c.unit_status(uid(c, "E60"), {"status": "RS"})
    clock.t += 15
    c.unit_status(uid(c, "E60"), {"status": "AV"})
    assert c.rigs.sharing("E60").on is on


def test_two_rigs_home_at_the_same_moment_are_both_home():
    """Each mark is read, changed and written in one go: the other rig's is never written over."""
    import threading
    c, clock = make()
    ends = {}
    gate, put = threading.Barrier(2, timeout=1), c.store.meta_put

    def slow(key, value):
        if key == rigs.HOME_KEY:
            try:
                gate.wait()                                 # both would be here at once without the lock
            except threading.BrokenBarrierError:
                pass
        return put(key, value)
    c.store.meta_put = slow
    us = [u for u in c.store.units() if u["name"] in ("E60", "E61")]
    clears = {u["id"]: {"cleared_at": clock.t} for u in us}
    c.rigs._board = lambda now: ({u["name"]: dict(u, station="S") for u in us}, set(), clears, {})
    c.firehouses = [{"name": "S", "ll": HOME}]

    def arrive(name):
        for _ in range(rigs.HOME_FIXES):
            try:
                c.rigs._at_home(name, f"{name}@example.org", {"lat": HOME[1], "lon": HOME[0]}, clock.t)
            except FixRefused as e:
                ends[name] = e.message
    ts = [threading.Thread(target=arrive, args=(n,)) for n in ("E60", "E61")]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert len(ends) == 2 and all(c.rigs.arrived(u["id"], clock.t) for u in us)


# -- only what was taken while sharing ---------------------------------------------------------------

@pytest.fixture
def slack(monkeypatch, no_slack):
    monkeypatch.setattr(rigs, "EARLY_SLACK_S", SLACK)


def test_a_fix_from_before_the_unit_was_put_on_the_call_is_too_old(slack):
    c, clock = make()
    clock.t += 100
    call(c, "E60")
    clock.t += 20
    assert refused(c, fix(clock, age=60)) == "too_old"                  # cached from before the call
    assert refused(c, fix(clock, age=20 - SLACK + 1)) == "too_old"      # a shade after it: within the margin
    assert c.rigs.positions() == {}
    assert c.rigs.take(fix(clock, age=20 - SLACK - 1), RIG, TAB)


def test_on_the_way_back_the_start_is_still_that_calls(slack):
    c, clock = make()
    clock.t += 100
    inc = call(c, "E60")
    clear_call(c, clock, inc, after=60)
    assert c.rigs.sharing("E60").reason == "returning"
    assert refused(c, fix(clock, age=90)) == "too_old"                  # before it was put on that call
    assert c.rigs.take(fix(clock, age=30), RIG, TAB)                    # taken on the call, sent on the way back


def test_a_fix_from_while_not_in_the_rig_is_too_old_once_back(slack):
    c, clock = make()
    call(c, "E60")
    clock.t += 60
    c.rigs.not_in_rig(RIG, TAB)
    clock.t += 60
    c.rigs.choose_phone(RIG, TAB)
    clock.t += 10
    assert refused(c, fix(clock, age=30)) == "too_old"
    assert c.rigs.take(fix(clock, age=2), RIG, TAB)


def test_another_phone_taking_over_starts_from_its_tap(slack):
    c, clock = make()
    call(c, "E60")
    clock.t += 60
    c.rigs.choose_phone(RIG, PHONE)
    clock.t += 10
    with pytest.raises(FixRefused, match="before"):
        c.rigs.take(fix(clock, age=30), RIG, PHONE)
    assert c.rigs.take(fix(clock, age=2), RIG, PHONE)


def test_the_last_tap_holds_for_the_next_hub(tmp_path, slack):
    c, clock = make(tmp_path)
    call(c, "E60")
    clock.t += 60
    c.rigs.not_in_rig(RIG, TAB)
    clock.t += 60
    c.rigs.choose_phone(RIG, TAB)
    c.shutdown()
    new, _ = make(tmp_path, clock)                                      # takes over: nothing in memory
    clock.t += 10
    assert refused(new, fix(clock, age=30)) == "too_old"
    assert new.rigs.take(fix(clock, age=2), RIG, TAB)
    assert set(json.loads(new.store.meta_get(rigs.TAP_KEY))) == {rigs.SWITCHED, str(person(new, RIG))}


def test_switched_on_during_a_call_the_share_starts_then(tmp_path, slack):
    c, clock = make(tmp_path, on=False)
    call(c, "E60")
    clock.t += 100
    post(c, action="set", key="on", value=True)
    clock.t += 20
    assert refused(c, fix(clock, age=60)) == "too_old"                  # after the call, before the switch
    c.shutdown()
    new, _ = make(tmp_path, clock)                                      # the next hub knows it too
    assert refused(new, fix(clock, age=60)) == "too_old"
    assert new.rigs.take(fix(clock, age=2), RIG, TAB)
    clock.t += 30
    post(new, action="set", key="on", value=True)                       # already on: nothing starts over
    assert new.rigs.take(fix(clock, age=20), RIG, TAB)


def test_moved_to_another_call_only_what_was_taken_since(slack):
    c, clock = make()
    call(c, "E60")
    clock.t += 60
    c.rigs.not_in_rig(RIG, TAB)
    clock.t += 60
    call(c, "E60")
    assert c.rigs.sharing("E60").on                                     # another call: sharing again
    clock.t += 20
    assert refused(c, fix(clock, age=30)) == "too_old"                  # from before it was moved
    assert c.rigs.take(fix(clock, age=2), RIG, TAB)


def test_a_taps_time_is_kept_before_it_takes_effect(monkeypatch, slack):
    c, clock = make()
    call(c, "E60")
    clock.t += 60
    c.rigs.not_in_rig(RIG, TAB)
    clock.t += 60
    write, seen = c.rigs._write, []
    monkeypatch.setattr(c.rigs, "_write",
                        lambda *a, **kw: (seen.append(c.rigs._taps()[str(person(c, RIG))] == clock.t), write(*a, **kw)))
    c.rigs.choose_phone(RIG, TAB)
    assert seen == [True]


# -- a rig on a call only by the full department rule (sizeup/cad/fulldept.py) ---------------------------------------


def _full_dept_rig(tmp_path):
    """A 60 Control mode call whose full department put E60 on, which nothing says has moved."""
    from tests.test_full_department import R, full
    r = R(tmp_path)
    add(r.cad, "Rig Tablet", RIG)
    post(r.cad, action="tie", id=person(r.cad, RIG), unit="E60")
    r.cad.rigs.choose_phone(RIG, TAB)
    post(r.cad, action="set", key="on", value=True)
    full(r)
    assert r.cad.store.unit(uid(r.cad, "E60"))["assumed"] is True
    assert not r.cad.rigs.sharing("E60").on
    return r


@pytest.mark.hand_dispatch_gate
def test_an_added_rig_shares_only_once_responding(tmp_path):
    r = _full_dept_rig(tmp_path)
    r.heard("E60", "Engine 60 responding", T0 + 60, "307-1-call_1-t0")
    assert r.cad.rigs.sharing("E60").reason == "on_call" and r.cad.rigs.sharing("E60").on


@pytest.mark.hand_dispatch_gate
def test_an_added_rig_shares_once_the_county_names_it(tmp_path):
    r = _full_dept_rig(tmp_path)
    r.change_(units=("DPT239", "E60"))
    assert r.cad.rigs.sharing("E60").reason == "on_call"


@pytest.mark.hand_dispatch_gate
def test_an_added_rig_taken_off_unmoved_has_no_way_back(tmp_path):
    r = _full_dept_rig(tmp_path)
    r.clock.t += 60
    r.paged("p1", "Port Chester Fire Department, Engine 62, respond to a fire alarm, 412 Sample Road.")
    assert not r.cad.store.unit(uid(r.cad, "E60"))["incident_id"]
    assert not r.cad.rigs.sharing("E60").on and r.cad.positions() == {}


@pytest.mark.hand_dispatch_gate
def test_a_fix_from_while_it_was_only_added_is_too_old_once_named(tmp_path, monkeypatch):
    monkeypatch.setattr(rigs, "EARLY_SLACK_S", SLACK)
    r = _full_dept_rig(tmp_path)
    r.clock.t += 300                                                    # still in quarters, only added
    r.change_(units=("DPT239", "E60"))
    r.clock.t += 20
    assert refused(r.cad, fix(r.clock, age=60)) == "too_old"            # after the assignment, before it was named
    assert r.cad.rigs.take(fix(r.clock, age=2), RIG, TAB)


@pytest.mark.hand_dispatch_gate
def test_the_apps_places_keep_an_added_rig_in_quarters(tmp_path):
    from tests.test_full_department import R, full
    r = R(tmp_path)
    r.cad.unit_station(uid(r.cad, "E60"), {"station": "PCFD Headquarters"})
    full(r)
    with r.cad.store.tx() as db:                                        # the call has a map point
        db.execute("UPDATE incidents SET lat = ?, lon = ?", CALL)
    m = next(m for m in r.cad.map_places() if m["unit"] == "E60")
    assert m["place"] == "station" and m["line_to"] is None
    r.heard("E60", "Engine 60 responding", T0 + 60, "307-1-call_1-t0")
    assert next(m for m in r.cad.map_places() if m["unit"] == "E60")["line_to"]


@pytest.mark.hand_dispatch_gate
def test_an_added_rig_taken_off_never_ends_the_way_home(tmp_path):
    from tests.test_full_department import R
    r = R(tmp_path)
    add(r.cad, "Rig Tablet", RIG)
    post(r.cad, action="tie", id=person(r.cad, RIG), unit="E60")
    r.cad.rigs.choose_phone(RIG, TAB)
    post(r.cad, action="set", key="on", value=True)
    r.county(eid="Z1", units=("E60",), location="9 Earlier Lane")
    r.clock.t += 600
    r.person("E60", "AQ")                                               # released straight to AQ: still on the way
    assert r.cad.rigs.sharing("E60").reason == "returning"
    r.clock.t += 100
    r.county()
    r.clock.t += 34
    r.paged()
    assert r.cad.store.unit(uid(r.cad, "E60"))["assumed"] is True
    r.clock.t += 6
    r.paged("p1", "Port Chester Fire Department, Engine 62, respond to a fire alarm, 412 Sample Road.")
    assert not r.cad.store.unit(uid(r.cad, "E60"))["incident_id"]
    assert r.cad.rigs.sharing("E60").reason == "returning"


@pytest.mark.hand_dispatch_gate
def test_not_in_the_rig_while_only_added_does_not_cover_the_real_assignment(tmp_path):
    r = _full_dept_rig(tmp_path)
    r.cad.rigs.not_in_rig(RIG, TAB)
    r.heard("E60", "Engine 60 responding", T0 + 60, "307-1-call_1-t0")
    assert r.cad.rigs.sharing("E60").reason == "on_call"
