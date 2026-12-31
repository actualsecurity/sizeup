"""A rig's route and times on a call (#1643) and who the app saw on it (#1669). Invented people and places."""
import json
import time

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.trips import CSV_COLUMNS, Trips
from sizeup.cloud.access import Identity
from tests.test_follow import AVA, BEN, P1, P2, Hub
from tests.test_rig_responding import key_up
from tests.test_rig_location import person, add, uid


class TripHub(Hub):
    def __init__(self, tmp_path, tie=False, keep=True):
        super().__init__(tmp_path, tie=tie)
        self.trips = self.cad.trips
        if keep:
            self.switch("on", True)

    def switch(self, key, value):
        self.cad.settings.post("rig_trips", {"action": "set", "key": key, "value": value, "operator": "x"})

    def call(self, kind="STRU", subtype="", unit="E60", north=3000.0):
        inc = self.cad.create({"type": kind, "subtype": subtype, "address": "100 Example Ave",
                               "lat": self.home[0] + north / 111_000, "lon": self.home[1], "operator": "x"})
        self.cad.dispatch(inc["id"], {"unit_ids": [uid(self.cad, unit)], "operator": "x"})
        self.clock.t += 5
        return inc

    def ready(self, inc, who=None, phone=P1, version=1):
        who = who or self.ava
        self.yes(who=who, phone=phone)
        self.pick(inc, who=who, phone=phone)
        if version is not None:
            self.trips.consent(who, phone, version)

    crew = False                    # True: Ben's phone rides with every go()
    says = True                     # the rig's own "on location", as the phones get to the call
    said = False
    call_at = 3000.0

    def two(self, inc):
        """Both on this call, riding together: what "sure" takes."""
        self.ready(inc)
        self.ready(inc, who=self.ben, phone=P2)
        self.crew = True

    def go(self, *norths, who=None, phone=P1, after=10, both=False):
        """Fixes `north` metres from the firehouse, each followed by the hub's look."""
        for n in norths:
            self.at(n, who=who, phone=phone, after=after)
            if both or self.crew:
                self.at(n + 5, who=self.ben, phone=P2, after=0)
            self.clock.t += 2
            self.trips.turn(self.f)
            if self.says and not self.said and abs(n - self.call_at) <= 100:
                self.there()

    def there(self):
        """The rig's own sign of arriving (a dispatcher's status), and the hub's next look."""
        self.said = True
        self.cad.unit_status(uid(self.cad, "E60"), {"status": "OL", "operator": "Lt. Test"})
        self.clock.t += 2
        self.trips.turn(self.f)

    def out(self, **kw):
        self.go(5, 5, **kw)
        self.cad.unit_status(uid(self.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})

    def clear(self):
        self.cad.unit_status(uid(self.cad, "E60"), {"status": "OL"})
        self.clock.t += 600
        self.cad.unit_status(uid(self.cad, "E60"), {"status": "AV"})

    def rows(self, table):
        self.trips.flush()
        return self.cad.store.q(f"SELECT * FROM {table}")

    def nothing(self):
        return not (self.rows("rig_trips") or self.rows("rig_points") or self.rows("call_crew"))

    def names(self, inc):
        return [c["name"] for c in self.trips.crew(inc["id"]) if c["removed_at"] is None and not c["maybe"]]

    def maybes(self, inc):
        return [c["name"] for c in self.trips.crew(inc["id"]) if c["maybe"]]


@pytest.fixture
def hub(tmp_path):
    return TripHub(tmp_path)


ROAD = (400, 800, 1300, 1800, 2300, 2900)


def test_off_by_default_keeps_nothing(tmp_path):
    hub = TripHub(tmp_path, keep=False)
    hub.ready(hub.call())
    hub.out()
    hub.go(*ROAD)
    assert not hub.trips.enabled() and hub.nothing()


def test_a_whole_trip(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    hub.go(400)
    left = hub.clock.t - 2
    hub.go(*ROAD[1:])
    arrived = hub.clock.t - 4                          # the last fix, before the rig said so
    hub.go(2905, 2890)                                   # about the scene: nothing kept
    hub.clear()
    hub.go(2880, after=30)                               # still there
    hub.go(2300, 1500, 700, 5)
    (t,) = hub.rows("rig_trips")
    assert (t["incident_id"], t["unit"], t["arrived_at"], t["back_at"]) == (inc["id"], "E60", arrived, hub.clock.t - 2)
    assert t["left_at"] is not None and t["left_at"] <= left and t["scene_left_at"] > arrived
    path = hub.trips.path(inc["id"], "E60")
    assert len(path["out"]) >= 4 and len(path["back"]) == 3
    assert max(p[1] for p in path["out"]) < hub.home[0] + 2950 / 111_000
    assert min(p[1] for p in path["out"]) > hub.home[0] + 250 / 111_000          # nothing at the firehouse
    (c,) = hub.trips.crew(inc["id"])                    # alone: the route is the rig's, the name only a "maybe"
    assert (c["name"], c["unit"], c["maybe"]) == ("Ava Sample", "E60", True)
    assert c["why"] == "no other phone with them"
    (a,) = hub.cad.store.q("SELECT enroute_at, cleared_at FROM assignments")
    assert (c["since"], c["until"]) == (a["enroute_at"], a["cleared_at"]) and c["since"] != t["left_at"]
    got = hub.trips.read(inc["id"])["trips"][0]
    assert got["drive_s"] == round(arrived - t["left_at"]) and got["estimate_s"] > 0 and got["route"]


def test_the_two_records_dont_mix(hub):
    hub.ready(hub.call())
    hub.out()
    hub.go(*ROAD)

    def columns(table):
        return [r["name"] for r in hub.cad.store.q(f"PRAGMA table_info({table})")]
    assert columns("rig_trips") == ["incident_id", "unit", "at", "left_at", "arrived_at", "scene_left_at", "back_at"]
    assert columns("rig_points") == ["incident_id", "unit", "leg", "at", "lat", "lon"]
    assert columns("call_crew") == ["id", "incident_id", "unit", "person", "assigned_at", "matched", "together", "apart", "sure", "removed_at", "removed_by", "maybe", "confirmed_at",
                                    "confirmed_by"]
    hub.trips.flush()
    kept = json.dumps(hub.rows("rig_trips") + hub.rows("rig_points"))
    assert P1 not in kept and "Ava" not in kept and AVA not in kept
    assert not [m for m in hub.log if "41." in m or "rig trips" in m]


@pytest.mark.parametrize("version", [None, 0])
def test_without_the_new_wordings_yes_nothing_at_all_is_written(hub, version):
    hub.ready(hub.call(), version=version)
    hub.out()
    hub.go(*ROAD)
    assert hub.f.positions() and hub.nothing()           # the live map has it; nothing of it is kept


def test_a_yes_withdrawn_on_the_way_keeps_nothing_more(hub):
    hub.ready(hub.call())
    hub.out()
    hub.go(400, 800)
    before = hub.rows("rig_points")
    hub.trips.consent(hub.ava, P1, 0)
    hub.go(1300, 1800, 2300, 2900)
    assert hub.rows("rig_points") == before and before
    assert hub.rows("rig_trips")[0]["arrived_at"] is None and not hub.names({"id": before[0]["incident_id"]})


def test_a_no_to_sharing_withdraws_the_wordings_yes_too(hub):
    hub.ready(hub.call())
    hub.yes(on=False)
    hub.yes()
    assert not hub.trips.may_keep(hub.ava, P1)


def test_a_tap_alone_puts_nobody_on(hub):
    inc = hub.call()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    hub.ready(inc)
    hub.go(2900, 2950, 3000)                             # met at the scene: never seen at the firehouse
    hub.f.say(hub.ava, P1, True)
    hub.go(3000)
    assert not hub.names(inc) and hub.nothing()


def test_a_tap_from_near_without_the_radio_keeps_nothing(hub):
    hub.r.scene = hub.f.following = True
    hub.f.put_on = lambda *a: ""
    inc = hub.call()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    hub.yes()
    hub.trips.consent(hub.ava, P1, 1)
    hub.pick(inc, to="scene")
    hub.go(1500, 2300, 2900, 3000)
    assert not hub.f.positions() and hub.nothing()


def test_left_at_another_time_than_the_rig_is_not_on_it(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.go(5, 5)
    hub.go(*ROAD)                                        # gone, and the rig never said en route
    assert not hub.names(inc)


def test_one_seen_going_alone_is_a_maybe_and_goes_after_seven_days(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    hub.go(400, 800, 1300)
    assert hub.maybes(inc) == ["Ava Sample"] and not hub.names(inc)
    hub.clear()
    hub.clock.t += 6 * 86400
    hub.trips.prune()
    assert hub.maybes(inc) == ["Ava Sample"]
    hub.clock.t += 86400 + 60
    assert hub.trips.crew(inc["id"]) == []
    hub.trips.prune()
    assert not hub.rows("call_crew")


def test_only_confirm_puts_a_maybe_on_the_list(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    hub.go(*ROAD)
    (c,) = hub.trips.crew(inc["id"])
    assert c["maybe"] and "Ava" not in hub.trips.csv(inc["id"])[0].decode()
    hub.trips.confirm(inc["id"], c["id"], "Officer O")
    (c,) = hub.trips.crew(inc["id"])
    assert not c["maybe"] and c["confirmed_by"] == "Officer O" and c["confirmed_at"] == hub.clock.t
    assert "Officer O" in hub.trips.csv(inc["id"])[0].decode()
    with pytest.raises(Exception, match="no such name"):
        hub.trips.confirm(inc["id"], c["id"], "Officer O")
    hub.clear()
    hub.clock.t += 8 * 86400
    hub.trips.prune()
    assert hub.names(inc) == ["Ava Sample"]              # confirmed: stays with the call


def test_a_maybe_said_no_to_stays_off(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    hub.go(400, 800, 1300)
    (c,) = hub.trips.crew(inc["id"])
    hub.trips.take_off(inc["id"], c["id"], "Officer O")
    hub.go(1800, 2300, 2900)
    assert hub.trips.crew(inc["id"]) == []


def test_a_phone_that_is_not_the_maps_rig_feeds_no_route(hub, monkeypatch):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    monkeypatch.setattr(hub.cad.rigs, "positions", lambda: {})       # the map shows somebody else's, or nobody's
    hub.go(*ROAD)
    assert not hub.rows("rig_trips") and not hub.rows("rig_points") and hub.maybes(inc) == ["Ava Sample"]


def test_two_on_one_rig_short_of_the_call_are_maybes_and_not_in_the_rig_takes_one_off(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.ready(inc, who=hub.ben, phone=P2)
    hub.go(5, 5, both=True)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    hub.go(400, 800, 1300, 1800, both=True)              # no arrival yet: nobody is sure
    assert hub.maybes(inc) == ["Ava Sample", "Ben Sample"] and not hub.names(inc)
    hub.f.say(hub.ben, P2, False)
    assert hub.maybes(inc) == ["Ava Sample"]


def test_one_who_drove_apart_from_the_rig_is_not_listed_for_arriving(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.ready(inc, who=hub.ben, phone=P2)
    hub.go(5, 5, both=True)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    for ava, ben in ((900, 400), (1700, 800), (2500, 1300), (2900, 1800)):
        hub.at(ava)
        hub.at(ben, who=hub.ben, phone=P2, after=0)
        hub.clock.t += 2
        hub.trips.turn(hub.f)
    assert not hub.names(inc)


def test_a_drill_keeps_nothing(hub):
    inc = hub.call(kind="DRILL")
    hub.ready(inc)
    hub.out()
    hub.go(*ROAD)
    assert hub.nothing()


def test_a_call_retyped_a_drill_loses_what_was_kept(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    hub.go(*ROAD)
    assert not hub.nothing()
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET type = 'DRILL' WHERE id = ?", (inc["id"],))
    assert hub.trips.read(inc["id"]) == {"trips": [], "crew": []}
    hub.trips.prune()
    assert hub.nothing()


def test_a_restart_in_the_middle_of_a_trip(hub):
    inc = hub.call()
    hub.ready(inc)
    hub.out()
    hub.go(400, 800)
    hub.trips.flush()
    before = hub.rows("rig_points")
    hub.trips = hub.cad.trips = Trips(hub.cad)
    hub.go(1300, 1800, 2300, 2900)
    after = hub.rows("rig_points")
    assert after[:len(before)] == before and len(after) > len(before)
    assert len(hub.rows("rig_trips")) == 1 and hub.maybes(inc) == ["Ava Sample"]


def test_a_standby_writes_nothing(hub):
    hub.ready(hub.call())
    hub.out()
    hub.cad.may_write = lambda: False
    hub.says = False
    hub.go(*ROAD)
    assert not hub.cad.store.q("SELECT * FROM rig_points") and not hub.cad.store.q("SELECT * FROM rig_trips")


def test_a_long_route_is_thinned(hub, monkeypatch):
    monkeypatch.setattr("sizeup.cad.trips.MAX_POINTS", 10)
    inc = hub.call(north=20_000)
    hub.ready(inc)
    hub.out()
    hub.go(*range(400, 4000, 100))
    assert 3 <= len(hub.trips.path(inc["id"], "E60")["out"]) < 20


def test_routes_go_after_a_year_and_with_the_call_names_stay_with_it(hub):
    inc = hub.call()
    hub.two(inc)
    hub.out()
    hub.go(*ROAD)
    hub.trips.flush()
    hub.clock.t += 366 * 86400
    hub.trips.prune()
    assert not hub.rows("rig_trips") and not hub.rows("rig_points") and hub.names(inc) == ["Ava Sample", "Ben Sample"]
    with hub.cad.store.tx() as db:
        db.execute("PRAGMA defer_foreign_keys = ON")
        for t in ("assignments", "events", "unit_history", "dispatches"):
            db.execute(f"DELETE FROM {t} WHERE incident_id = ?", (inc["id"],))
        db.execute("DELETE FROM incidents WHERE id = ?", (inc["id"],))
    assert hub.nothing()


def test_the_days_are_a_setting(hub):
    hub.switch("keep_days", 30)
    assert hub.trips.keep_days() == 30 and hub.cad.settings_get()["rig_trips"] == {"on": True, "keep_days": 30}
    with pytest.raises(Exception, match="keep_days"):
        hub.switch("keep_days", 0)


def test_a_tied_phone_is_listed_only_with_an_answer(tmp_path):
    hub = TripHub(tmp_path, tie=True)
    from tests.test_rig_location import RIG, TAB, person
    hub.f.signs = True
    inc = hub.call()
    rig = str(person(hub.cad, RIG))
    hub.trips.consent(rig, TAB, 1)

    def tied(*norths):
        for n in norths:
            hub.clock.t += 10
            try:
                hub.cad.rigs.take({"lat": hub.home[0] + n / 111_000, "lon": hub.home[1], "at": hub.clock.t}, RIG, TAB)
            except hub.cad.rigs.Refused:
                pass
            hub.clock.t += 2
            hub.trips.turn(hub.f)
    tied(5, 5)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    tied(*ROAD)
    assert hub.rows("rig_points") and hub.rows("rig_trips")[0]["arrived_at"]
    assert not hub.names(inc)                            # nothing said they were coming
    hub.pick(inc, who=rig, phone=TAB)
    tied(2950)
    assert hub.maybes(inc) == ["Rig Tablet"]


# -- who may see it -------------------------------------------------------------------------------------------

NOBODY = (404, b"not found\n", "text/plain")


@pytest.fixture
def seen(hub):
    inc = hub.call()
    hub.two(inc)
    hub.out()
    hub.go(*ROAD)
    hub.trips.flush()
    for name, role, app_role in (("Viewer V", "viewer", ""), ("Member M", "viewer", "firefighter"),
                                 ("Driver D", "viewer", "chauffeur"), ("Disp D", "dispatcher", ""),
                                 ("Officer O", "viewer", "officer"), ("Admin A", "app_admin", ""),
                                 ("Root R", "platform_admin", ""), ("Gone G", "viewer", "officer")):
        email = f"{name.split()[0].lower()}@example.org"
        add(hub.cad, name, email, role)
        with hub.cad.store.tx() as db:
            db.execute("UPDATE operators SET app_role = ?, active = ? WHERE email = ?",
                       (app_role, int(name != "Gone G"), email))
    return hub, CadApi(hub.cad), inc


def who(name):
    return Identity(f"{name}@example.org", name) if name else None


def paths(inc):
    base = f"/api/cad/incident/{inc['id']}"
    return [(f"{base}/trips", ""), (f"{base}/trips/route", "unit=E60"), (f"{base}/crew.csv", "")]


@pytest.mark.parametrize("name", ["viewer", "member", "driver", "disp", "gone", "stranger", None])
def test_everyone_else_gets_nothing_not_even_a_hint(seen, name):
    hub, api, inc = seen
    other = hub.call(unit="E61")                         # a call with nothing kept answers the same
    for i in (inc, other, {"id": 999}):
        for path, query in paths(i):
            assert api.get(path, query, who(name))[:3] == NOBODY
    row = hub.rows("call_crew")[0]["id"]
    for i, action in ((inc, "remove"), (other, "remove"), (inc, "confirm")):
        got = api.post(f"/api/cad/incident/{i['id']}/crew", json.dumps({"action": action, "id": row}).encode(), who(name))
        assert got[0] in (403, 404) and b"Ava" not in got[1]
        if name not in ("gone", None):
            assert got == NOBODY
    assert hub.names(inc) == ["Ava Sample", "Ben Sample"]
    out = json.loads(api.get("/api/cad/whoami", "", who(name))[1])
    assert "crew_records" not in out


@pytest.mark.parametrize("name", ["officer", "admin", "root"])
def test_officers_and_admins_see_and_correct_it(seen, name):
    hub, api, inc = seen
    assert json.loads(api.get("/api/cad/whoami", "", who(name))[1])["crew_records"]
    (base, _), (route, q), (table, _) = paths(inc)
    got = json.loads(api.get(base, "", who(name))[1])
    assert got["trips"][0]["unit"] == "E60" and [c["name"] for c in got["crew"]] == ["Ava Sample", "Ben Sample"]
    assert json.loads(api.get(route, q, who(name))[1])["out"]
    code, body, ctype, headers = api.get(table, "", who(name))
    assert code == 200 and body.decode().splitlines()[0] == ",".join(CSV_COLUMNS) and "Ava Sample" in body.decode()
    row = got["crew"][0]["id"]
    body = json.dumps({"action": "remove", "id": row}).encode()
    assert api.post(f"/api/cad/incident/{inc['id']}/crew", body, who(name))[0] == 200
    c = json.loads(api.get(base, "", who(name))[1])["crew"][0]
    assert c["removed_at"] and c["removed_by"]
    hub.go(2950)                                         # taken off stays off
    assert hub.names(inc) == ["Ben Sample"]


def test_nothing_of_it_is_in_the_pages_state_or_settings(seen):
    hub, api, inc = seen
    state = json.dumps(hub.cad.state())
    assert "call_crew" not in state and "crew_records" not in state and "scene_left_at" not in state
    assert "Ava" not in json.dumps(hub.cad.settings_get()["rig_trips"])


def test_the_point_of_the_other_rig_names_nobody(seen):
    hub, api, inc = seen
    assert BEN not in json.dumps(hub.trips.read(inc["id"]))


# -- a chief, in their own car ----------------------------------------------------------------------------------


def chiefs(tmp_path, version=1):
    from tests.test_chief_cars import CAR, going
    from tests.test_chief_cars import Hub as Cars
    hub = Cars(tmp_path)
    trips = hub.cad.trips
    hub.cad.settings.post("rig_trips", {"action": "set", "key": "on", "value": True, "operator": "x"})
    inc = going(hub)
    if version:
        trips.consent(hub.ava, P1, version)
    hub.cad.rigs.choose_phone(AVA, P1)
    return hub, inc, CAR


def drive(hub, inc, *south):
    """The car's places `south` metres south of the call."""
    from tests.test_rig_location import CALL
    for d in south:
        hub.clock.t += 40
        hub.cad.rigs.take({"lat": CALL[0] - d / 111_000, "lon": CALL[1], "at": hub.clock.t}, AVA, P1)
        hub.clock.t += 2
        hub.cad.trips.turn(hub.f)


def test_a_chief_who_drove_there_is_listed_and_the_car_has_no_route(tmp_path):
    hub, inc, car = chiefs(tmp_path)
    drive(hub, inc, 2000, 1500, 900, 400, 50)
    (c,) = hub.cad.trips.crew(inc["id"])
    assert (c["name"], c["unit"], c["why"]) == ("Ava Sample", car, "own car")
    hub.cad.trips.flush()
    assert not hub.cad.store.q("SELECT * FROM rig_points") and not hub.cad.store.q("SELECT * FROM rig_trips")


def test_a_chief_first_seen_at_the_call_is_not_listed(tmp_path):
    hub, inc, car = chiefs(tmp_path)
    drive(hub, inc, 60, 50, 40)
    assert not hub.cad.trips.crew(inc["id"])


def test_those_in_a_rig_sent_on_are_listed_on_the_next_call_too(hub):
    hub.r.scene = hub.f.following = True
    hub.f.put_on = lambda *a: ""
    inc = hub.call()
    hub.two(inc)
    hub.out()
    hub.go(400, 800, 1300, 1800, 2300, 2900)
    assert hub.names(inc) == ["Ava Sample", "Ben Sample"]
    hub.clock.t += 600
    second = hub.cad.create({"type": "STRU", "address": "200 Example Ave", "lat": hub.home[0] + 6000 / 111_000,
                             "lon": hub.home[1], "operator": "x"})
    hub.cad.dispatch(second["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    hub.call_at, hub.said = 6000.0, False
    hub.go(3300, 3900, 4600, 5300, 5990)
    got = hub.trips.crew(second["id"])
    assert [c["name"] for c in got if not c["maybe"]] == ["Ava Sample", "Ben Sample"]
    assert all(c["why"] == "stayed with it" for c in got)
    trip = hub.trips.read(second["id"])["trips"][0]
    assert trip["left_at"] is None and trip["arrived_at"] and trip["drive_s"] is None


def test_with_no_admin_yet_a_sign_in_still_sees_nothing(hub):
    assert not json.loads(CadApi(hub.cad).get("/api/cad/whoami", "", who("newcomer"))[1]).get("crew_records")


def pair_row(hub, done, apart):
    """This phone's row in #1666's table for the pick that stands."""
    ((person, answer),) = hub.f.picks().items()
    hub.f._write(("INSERT OR REPLACE INTO responder_follow_pair (person, device, unit, tap, done, apart) VALUES "
                  "(?, ?, ?, ?, ?, ?)", (person, P1, str(uid(hub.cad, "E60")), answer["acted_at"], done, apart)))


def with_the_rig(tmp_path, radio=True, ben=False):
    """"Responding with the rig" (#1656): seen at its firehouse, then the rig's radio, and the hub's own pair row."""
    hub = TripHub(tmp_path)
    hub.r.scene = hub.f.following = True
    inc = hub.call()
    hub.yes()
    hub.pick(inc, to="scene")
    hub.trips.consent(hub.ava, P1, 1)
    if ben:
        hub.ready(inc, who=hub.ben, phone=P2)
        hub.crew = True
    hub.go(5, 5)
    if radio:
        key_up(hub, after=2)
        hub.f.turn()
        hub.go(5)                                        # in the rig, still at the firehouse
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    hub.go(*ROAD)
    return hub, inc


def test_a_tap_without_the_radio_is_not_in_the_rig(tmp_path):
    hub, inc = with_the_rig(tmp_path, radio=False)
    assert hub.nothing()


def test_picked_heard_and_seen_with_the_rig_alone_is_still_a_maybe(tmp_path):
    hub, inc = with_the_rig(tmp_path)
    assert hub.maybes(inc) == ["Ava Sample"] and not hub.names(inc) and hub.rows("rig_points")


def test_picked_heard_and_seen_with_the_rig_and_another_phone_is_sure(tmp_path):
    hub, inc = with_the_rig(tmp_path, ben=True)
    assert hub.names(inc) == ["Ava Sample", "Ben Sample"]


@pytest.mark.parametrize("apart", [0, 1])
def test_the_rig_left_without_them(tmp_path, apart):
    hub = TripHub(tmp_path)
    hub.ready(hub.call())
    pair_row(hub, 0, apart)
    hub.out()
    hub.go(*ROAD)                                  # the same ride counts but for what #1666 found
    assert hub.nothing() == bool(apart)


# -- the review's cases ---------------------------------------------------------------------------------------


def apart_then(hub, inc, ava, ben):
    """One look with the two phones `ava` and `ben` metres north of the firehouse."""
    hub.at(ava)
    hub.at(ben, who=hub.ben, phone=P2, after=0)
    hub.clock.t += 2
    hub.trips.turn(hub.f)


def test_riding_together_only_after_getting_there_is_not_sure(hub):
    inc = hub.call()
    hub.two(inc)
    hub.crew = False
    hub.go(5, 5, both=True)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    for ava, ben in ((900, 400), (1700, 800), (2500, 1300), (2900, 1800), (2900, 2500), (2900, 2895)):
        apart_then(hub, inc, ava, ben)
    hub.there()
    for n in (3100, 3400, 3700):                          # on the scene, 800 m together with the rig
        apart_then(hub, inc, n, n + 5)
    assert not hub.names(inc) and set(hub.maybes(inc)) <= {"Ava Sample", "Ben Sample"}


def test_a_car_that_sets_off_long_after_the_rig_is_not_sure(hub):
    inc = hub.call()
    hub.two(inc)
    hub.says = False
    hub.go(5, 5)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": "Lt. Test"})
    hub.clock.t += 100                                    # the rig is gone; both are still here
    hub.go(5, 5)
    hub.go(*ROAD)
    hub.there()
    hub.go(2950)
    assert not hub.names(inc) and hub.maybes(inc) == ["Ava Sample", "Ben Sample"]


def test_a_car_that_gets_there_long_after_the_rig_is_not_sure(hub):
    inc = hub.call()
    hub.two(inc)
    hub.says = False
    hub.out()
    hub.go(400, 800, 1300)
    hub.there()                                           # the rig is there; they are a third of the way
    hub.go(1500, 1700, 1900, 2100, 2300, 2600, 2900)
    assert not hub.names(inc)


@pytest.mark.parametrize("leaving, arriving", [("App and radio · auto", "Lt. Test"), ("Lt. Test", None),
                                               ("Ava Sample · app answer", "Lt. Test"), ("", "Lt. Test")])
def test_without_both_of_the_rigs_own_signs_nobody_is_sure(hub, leaving, arriving):
    inc = hub.call()
    hub.two(inc)
    hub.says = False
    hub.go(5, 5)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "operator": leaving})
    hub.go(*ROAD)
    if arriving:
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OL", "operator": arriving})
    hub.go(2950)
    assert not hub.names(inc)


def test_which_signs_are_the_rigs_own(hub):
    inc = hub.call()
    unit = next(u for u in hub.cad.store.units() if u["name"] == "E60")
    t = hub.clock.t

    def signs():
        return hub.trips._signs({}, inc["id"], unit, {"assigned_at": t})

    def report(data):
        with hub.cad.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO source_reports (source, ref, rank, incident_id, first_seen, updated_at, "
                       "data) VALUES ('cadtimes', 'r', 1, ?, ?, ?, ?)", (inc["id"], t, t, json.dumps(data)))
    report({"times": {"responding": t + 10, "on_location": t + 20}, "unit_times": {}})
    assert signs() == (None, None)                        # the call's times say nothing of this rig
    report({"unit_times": {"E60": {"responding": t + 30, "on_location": t + 300}}})
    assert signs() == (t + 30, t + 300)
    with hub.cad.store.tx() as db:
        db.execute("INSERT INTO status_hints (traffic_id, unit, unit_id, status, intent, heard_at, incident_id, "
                   "created_at, expires_at, outcome) VALUES ('h', 'E60', ?, 'RS', 'enroute', ?, ?, ?, ?, 'accepted')",
                   (unit["id"], t + 12, inc["id"], t, t))
    assert signs() == (t + 12, t + 300)                   # the radio; the earliest of each


def test_a_crew_line_holds_no_time_of_a_phone(hub):
    inc = hub.call()
    hub.two(inc)
    hub.out()
    hub.go(*ROAD)
    hub.trips.flush()
    lines = hub.rows("call_crew")
    (t,) = hub.rows("rig_trips")
    phones = {p["at"] for p in hub.rows("rig_points")} | {t["at"], t["left_at"], t["arrived_at"]}
    assert len(lines) == 2 and hub.names(inc) == ["Ava Sample", "Ben Sample"]
    assert not phones & {v for line in lines for v in line.values() if isinstance(v, float)}
    assert {line["assigned_at"] for line in lines} == {hub.cad.store.q("SELECT assigned_at FROM assignments")[0]["assigned_at"]}
    assert min(line["id"] for line in lines) > 1000       # no counting up: nothing says who was written first
    shown = hub.trips.crew(inc["id"])
    assert len({(c["since"], c["until"]) for c in shown}) == 1 and shown[0]["since"] not in phones


@pytest.mark.parametrize("says_no", ["sharing", "wording", "not_in_rig"])
def test_a_no_drops_the_points_not_written_yet(hub, monkeypatch, says_no):
    monkeypatch.setattr("sizeup.cad.trips.FLUSH_S", 1e9)
    inc = hub.call()
    hub.two(inc)
    hub.out()
    hub.go(*ROAD[:3])
    hub.trips.flush()
    written = len(hub.rows("rig_points"))
    for n in ROAD[3:]:
        hub.at(n)
        hub.at(n + 5, who=hub.ben, phone=P2, after=0)
        hub.clock.t += 2
        hub.trips.turn(hub.f)
    assert hub.trips._points
    if says_no == "sharing":
        hub.f.consent(hub.ben, P2, False)
    elif says_no == "wording":
        hub.trips.consent(hub.ben, P2, 0)
    else:
        hub.f.say(hub.ben, P2, False)
    hub.trips.flush()
    assert len(hub.rows("rig_points")) == written


def test_ten_phones_on_three_rigs_cost_little(hub, monkeypatch):
    rigs_ = ("E60", "E61", "L31")
    inc = hub.call()
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, u) for u in rigs_[1:]], "operator": "x"})
    riders = []
    for i in range(10):
        email = f"rider{i}@example.org"
        add(hub.cad, f"Rider {i}", email)
        with hub.cad.store.tx() as db:
            db.execute("UPDATE operators SET rank = 'lt' WHERE email = ?", (email,))
        who_, phone, unit = str(person(hub.cad, email)), f"phone-{i}", rigs_[i % 3]
        hub.yes(who=who_, phone=phone)
        hub.pick(inc, unit=unit, who=who_, phone=phone)
        hub.trips.consent(who_, phone, 1)
        riders.append((who_, phone, i % 3))

    def move(north):
        hub.clock.t += 10
        for who_, phone, k in riders:
            hub.at(north + 3 * k, who=who_, phone=phone, after=0)
        hub.clock.t += 2
    for _ in range(2):
        move(5)
        hub.trips.turn(hub.f)
    for unit in rigs_:
        hub.cad.unit_status(uid(hub.cad, unit), {"status": "RS", "operator": "Lt. Test"})
    writes, real, mine_ = [], hub.cad.store.tx, []
    took = 0.0
    for north in ROAD:
        move(north)
        with monkeypatch.context() as m:
            m.setattr(hub.cad.store, "tx", lambda: writes.append(1) or real())
            start = time.perf_counter()
            hub.trips.turn(hub.f)
            took = max(took, time.perf_counter() - start)
        mine_.append(len(writes))
    assert len(hub.rows("call_crew")) == 10
    print(f"slowest look {took * 1000:.0f} ms, {len(writes)} writes over {len(ROAD)} looks")
    assert len(writes) <= 5 * len(riders) and took < 2.0         # a few a line, over the whole trip
    settled = len(writes)
    with monkeypatch.context() as m:                      # nothing moved: nothing written
        m.setattr(hub.cad.store, "tx", lambda: writes.append(1) or real())
        hub.clock.t += 2
        hub.trips.turn(hub.f)
    assert len(writes) == settled
    with monkeypatch.context() as m:                      # neither a fix nor the state comes through here
        m.setattr(hub.trips, "_turn", lambda f: pytest.fail("the position path ran the trips"))
        hub.at(3000, who=riders[0][0], phone=riders[0][1])
        hub.cad.state()


def test_merged_and_separated_calls(hub):
    first = hub.call()
    hub.two(first)
    hub.out()
    hub.go(*ROAD)
    hub.trips.flush()
    other = hub.cad.create({"type": "STRU", "address": "300 Example Ave", "lat": hub.home[0] + 0.02,
                            "lon": hub.home[1], "operator": "x"})
    assert hub.trips.read(other["id"]) == {"trips": [], "crew": []}
    with hub.cad.store.tx() as db:                        # the first folded into the other, as Store._merged records it
        hub.cad.store._merged(db, first["id"], other["id"], hub.clock.t)
    got = hub.trips.read(other["id"])
    assert [t["unit"] for t in got["trips"]] == ["E60"] and hub.names(other) == ["Ava Sample", "Ben Sample"]
    assert hub.trips.path(other["id"], "E60")["out"]
    with hub.cad.store.tx() as db:
        db.execute("INSERT INTO call_crew (id, incident_id, unit, person, assigned_at, maybe) VALUES (5000, ?, 'E60', ?, "
                   "?, 1)", (other["id"], int(hub.ava), hub.clock.t))
    assert hub.names(other) == ["Ava Sample", "Ben Sample"] and not hub.maybes(other)     # one line each
    with hub.cad.store.tx() as db:
        db.execute("DELETE FROM incident_merges WHERE incident_id = ?", (first["id"],))
    assert hub.names(first) == ["Ava Sample", "Ben Sample"] and hub.trips.read(first["id"])["trips"]
    assert not hub.trips.read(other["id"])["trips"] and hub.maybes(other) == ["Ava Sample"]
