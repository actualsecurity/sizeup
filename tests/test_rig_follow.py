"""In the rig until they aren't (#1401, the `rig_follow` feature). Invented people and places."""
import itertools
import random
import threading
from types import SimpleNamespace

import pytest

from sizeup import responders as R
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from sizeup.cad import rigs as rig
from sizeup.manning import Manning
from sizeup.cad.store import CadError, OosLocked, app_only, assumed
from sizeup.cloud.hubstore import MonitorDb
from sizeup.follow import Follow
from tests.test_api_v1_rigs import fits
from tests.test_chief_cars import CAR, PB, Hub as Cars, Watched, a_call, going
from tests.test_follow import AVA, BEN, P1, P2, Api, Hub, call
from tests.test_rig_location import CALL, add, make, person, post, status_of, uid

FAR_AWAY = 40_000.0                      # metres north of the firehouse, and of the call


def other(hub, *units):
    inc = hub.cad.create({"type": "STRU", "address": "200 Example Ave", "lat": CALL[0] + 0.004, "lon": CALL[1],
                          "operator": "x"})
    if units:
        hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, u) for u in units], "operator": "x"})
    return inc


def keyed(hub, unit="E60"):
    """A transmission of this rig's now: with it "Responding with the rig" counts (#1656; test_rig_pair.py tests what
    happens without)."""
    row = {"id": f"w{next(KEYED)}", "start": hub.clock.t, "end": hub.clock.t, "rig": unit, "text": "mumble",
           "channel": sorted(hub.cad.s.tactical)[0], "updated_at": hub.clock.t}
    with hub.cad.store.tx() as db:
        db.execute(f"INSERT INTO radio_traffic ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                   list(row.values()))


KEYED = itertools.count()


def seen_there(hub, who, phone, unit="E60"):
    """The phone's last known place, at the rig's firehouse: with it the phone may be the rig's (#1656)."""
    u = hub.f._unit(str(uid(hub.cad, unit)))
    lat, lon = hub.home
    hub.f.sighted((who, phone), u, {"lat": lat, "lon": lon, "at": hub.clock.t, "accuracy": 10.0})


class FollowHub(Hub):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.r.scene = self.f.following = True
        self.put = []
        self.f.put_on = lambda *a: self.put.append(a)

    def with_rig(self, inc, unit="E60", who=None, phone=P1, **more):
        keyed(self, unit)
        seen_there(self, who or self.ava, phone, unit)
        self.seq += 1
        return self.r.set_response(who or self.ava, phone, inc["id"], {
            "status": "responding", "to": "scene", "rig": str(uid(self.cad, unit)), "seq": self.seq, "age_s": 0, **more})

    def listed(self, inc, who=None):
        items = self.r.responders(inc["id"], who or self.ava, P1)["items"]
        return next((i for i in items if i["person"]["id"] == (who or self.ava)), None)

    def redirect(self, unit="E60"):
        """The county sends the rig to a new call."""
        self.clock.t += 60
        return other(self, unit)


@pytest.fixture
def hub(tmp_path):
    return FollowHub(tmp_path)


def inside(hub, north=3000.0):
    """A call with E60 on it and out, and Ava in E60 by her own answer, `north` metres from the firehouse."""
    inc = call(hub.cad, "E60")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.clock.t += 5
    hub.yes()
    hub.with_rig(inc)
    hub.at(north)
    return inc


def test_with_the_rig_from_near_puts_the_phone_in_it(hub):
    inside(hub)
    assert "E60" in hub.f.positions() and hub.mine()["phase"] == "in_rig" and not hub.mine().get("ask")
    assert hub.put and hub.put[0][1] == uid(hub.cad, "E60")


def test_it_is_offered_and_older_answers_are_unchanged(hub):
    inc = call(hub.cad, "E60")
    choice = hub.r.responders(inc["id"], hub.ava, P1)["rig_choice"]
    assert str(uid(hub.cad, "E60")) in {r["id"] for r in choice["scene_rigs"]}
    hub.r.scene = False
    assert "scene_rigs" not in hub.r.responders(inc["id"], hub.ava, P1)["rig_choice"]
    with pytest.raises(R.Invalid):
        hub.with_rig(inc)


def test_a_phone_far_away_moves_no_rig(hub):
    inside(hub, FAR_AWAY)
    assert not hub.f.positions() and not hub.put
    assert (hub.mine()["share"], hub.mine()["reason"]) == (False, "too_far")


def test_no_place_in_time_moves_no_rig_and_a_new_tap_tries_again(hub):
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes()
    hub.with_rig(inc)
    hub.clock.t += 200
    assert hub.mine()["reason"] == "no_place" and not hub.mine()["share"]
    hub.with_rig(inc)
    hub.at(500)
    assert hub.mine()["phase"] == "in_rig"


def test_without_the_yes_to_sharing_nothing_happens(hub):
    inc = call(hub.cad, "E60")
    hub.with_rig(inc)
    assert not hub.at(500)["share"] and not hub.f.positions() and not hub.put


def test_a_redirected_rig_takes_them_along(hub):
    inc = inside(hub)
    new = hub.redirect()
    got = hub.at(3100)
    assert got["share"] and got["kept"] and not got["ask"] and "E60" in hub.f.positions()
    assert hub.mine()["incident_id"] == str(new["id"])
    mine = hub.listed(new)
    assert (mine["status"], mine["to"], mine["rig"]["name"], mine["by_hub"]) == ("responding", "scene", "E60", True)
    assert hub.listed(inc) is None


def test_it_takes_them_without_the_phone_sending(hub):
    inside(hub)
    new = hub.redirect()
    hub.f.turn()
    assert hub.listed(new)["by_hub"]


def test_where_the_rig_had_arrived_their_answer_says_arrived(hub):
    inc = inside(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("onscene")})
    hub.clock.t += 60
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("free")})   # cleared there, call open
    new = hub.redirect()
    hub.f.turn()
    assert hub.listed(new)["by_hub"] and hub.listed(inc)["status"] == "arrived"


def test_their_own_answer_on_the_new_call_stands(hub):
    inside(hub)
    hub.clock.t += 30
    new = other(hub)
    hub.seq += 1
    hub.r.set_response(hub.ava, P1, new["id"], {"status": "responding", "to": "station", "seq": hub.seq, "age_s": 0})
    hub.clock.t += 30
    hub.cad.dispatch(new["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.f.turn()
    assert hub.listed(new)["to"] == "station" and "by_hub" not in hub.listed(new)


def test_not_in_the_rig_wins_and_takes_the_hubs_answer_with_it(hub):
    inside(hub)
    new = hub.redirect()
    hub.f.turn()
    hub.f.say(hub.ava, P1, False)
    assert not hub.f.positions() and hub.listed(new) is None


def test_a_phone_that_stayed_is_asked_after_it_stops_feeding_the_rig(hub):
    inside(hub)
    new = hub.redirect()
    hub.f.turn()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for _ in range(3):
        got = hub.at(3000, after=50)
        assert not got["ask"] and "E60" in hub.f.positions()
    for _ in range(3):
        got = hub.at(3000, after=50)
    assert got["ask"] and not hub.f.positions()
    hub.clock.t += 16 * 60
    hub.f.turn()
    assert hub.listed(new) is None


def test_a_phone_that_left_with_the_rig_is_not_asked(hub):
    inside(hub)
    hub.redirect()
    hub.f.turn()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for i in range(8):
        got = hub.at(3000 + 200 * i, after=50)
    assert not got["ask"] and "E60" in hub.f.positions()


def test_two_phones_in_it_both_follow(hub):
    inc = inside(hub)
    hub.yes(who=hub.ben, phone=P2)
    hub.with_rig(inc, who=hub.ben, phone=P2)
    hub.at(3010, who=hub.ben, phone=P2)
    new = hub.redirect()
    hub.f.turn()
    assert hub.listed(new)["by_hub"] and hub.listed(new, hub.ben)["by_hub"]


def test_a_duty_and_the_feature_off_follow_nobody(hub):
    inside(hub)
    hub.f.following = False
    new = hub.redirect()
    hub.f.turn()
    assert hub.listed(new) is None


@pytest.mark.parametrize("on", [True, False])
def test_a_position_answer_says_which_call_the_rig_is_on(tmp_path, on):
    """The field the app watches for a move; left out without the feature."""
    api = Api(tmp_path)
    hub = api.hub
    hub.f.following = on
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes()
    hub.pick(inc)

    def put():
        hub.clock.t += 10
        got = api.call("PUT", "/api/v1/me/rig/position", body={"fixes": [{"lat": 41.0050, "lon": -73.67, "age_s": 0}]})
        fits("RigFixResult", got)
        return got

    assert put().get("incident_id", "left out") == (str(inc["id"]) if on else "left out")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("free")})
    new = other(hub, "E60")
    assert put().get("incident_id", "left out") == (str(new["id"]) if on else "left out")


# -- with chief cars and driver lists on too (#1422, #1393) -------------------------------------------------------------

CY, DEE = "cy@example.org", "dee@example.org"
PC, PD = "phone-cy", "phone-dee"


class All(Cars):
    """rig_follow, chief_cars and driver_lists: Ava and Ben are chiefs tied to their cars, Cy drives, Dee is tied to
    E60. All four have every one of the department's apparatus on their driver list: only a driver moves a rig."""

    def __init__(self, tmp_path, chiefs=True):
        super().__init__(tmp_path)
        self.r.scene = self.f.following = True
        self.cars.chiefs = chiefs
        self.f.put_on = self.cars.put
        self.cad.driver_lists = True
        for name, email in (("Cy Sample", CY), ("Dee Sample", DEE)):
            add(self.cad, name, email)
        with self.cad.store.tx() as db:
            db.execute("UPDATE operators SET rank = 'lt' WHERE email IN (?, ?)", (CY, DEE))
            db.execute("UPDATE operators SET rigs = ? WHERE email IN (?, ?, ?, ?)",
                       (",".join(u["name"] for u in self.cad.store.units() if u["kind"] != "chief"), AVA, BEN, CY, DEE))
        self.cy, self.dee = str(person(self.cad, CY)), str(person(self.cad, DEE))

    heard = True                                    # the rig's radio keys up with each tap
    there_first = True                              # ... and the phone was last at the rig's firehouse

    def answer(self, inc, to="scene", unit=None, who=None, phone=P1, status="responding", **kw):
        if unit and to == "scene" and status == "responding" and self.r.scene:
            if self.heard:
                keyed(self, unit)
            if self.there_first and who is not None and self.f._unit(str(uid(self.cad, unit))) is not None:
                seen_there(self, who, phone, unit)
        return super().answer(inc, to, unit, who, phone, status, **kw)

    def with_rig(self, inc, who=None, phone=PC, unit="E60", **kw):
        return self.answer(inc, who=who or self.cy, phone=phone, unit=unit, **kw)

    def near_call(self, who=None, phone=PC, north=500.0, turn=True):
        self.clock.t += 10
        lat, lon = self.home
        got = self.f.take(who or self.cy, phone, {"lat": lat + north / 111_000, "lon": lon, "at": self.clock.t})
        if turn:
            self.turn()
        return got

    def there(self, who=None, phone=PC, inc=None):
        self.yes(who or self.cy, phone)
        self.with_rig(inc, who=who, phone=phone)
        return self.near_call(who, phone)


def empty(hub):
    return a_call(hub)


@pytest.mark.parametrize("chiefs", [True, False])
def test_with_the_rig_puts_it_on_once_the_phone_is_in_it(tmp_path, chiefs):
    hub = All(tmp_path, chiefs)
    inc = empty(hub)
    hub.yes(hub.cy, PC)
    hub.with_rig(inc)
    assert hub.on(inc, "E60") is None and hub.mine(inc, hub.cy)["state"] == "waiting"
    hub.near_call(turn=False)                                       # put(): no turn needed
    a = hub.on(inc, "E60")
    assert a and not hub.only(a["id"]) and status_of(hub.cad, "E60") == hub.cad.store.lists.status_for("enroute")
    hub.turn()
    assert hub.mine(inc, hub.cy) == {"id": str(uid(hub.cad, "E60")), "name": "E60", "state": "on"}
    assert not hub.rows()                                           # nobody's car


@pytest.mark.parametrize("how", ["far", "no location"])
def test_with_the_rig_from_far_or_without_location_puts_nothing_on(tmp_path, how):
    hub = All(tmp_path)
    inc = empty(hub)
    if how == "far":
        hub.yes(hub.cy, PC)
    hub.with_rig(inc)
    if how == "far":
        hub.near_call(north=40_000)
    assert hub.on(inc, "E60") is None
    assert hub.mine(inc, hub.cy) == {"id": str(uid(hub.cad, "E60")), "name": "E60", "state": "not_put",
                                     "why": "no_location"}


def test_only_a_driver_of_a_rig_puts_it_on(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = '' WHERE email = ?", (CY,))
    hub.there(inc=inc)
    assert hub.on(inc, "E60") is None and hub.mine(inc, hub.cy) is None


def test_chief_cars_off_has_no_cars_and_a_station_pick_writes_nothing(tmp_path):
    hub = All(tmp_path, chiefs=False)
    inc = going(hub)                                                # Ava, to the scene, in no rig
    assert not hub.rows() and hub.mine(inc) is None
    assert not hub.cars.is_car("2391") and hub.cars.car_of("ava@example.org") is None
    hub.yes(hub.cy, PC)
    hub.with_rig(inc, to="station")
    assert hub.on(inc, "E60") is None and hub.mine(inc, hub.cy) is None


def test_a_chiefs_own_car_behaves_as_before_and_with_the_rig_takes_the_rig_instead(tmp_path):
    hub = All(tmp_path)
    inc = going(hub)
    assert hub.on(inc) and hub.mine(inc)["state"] == "on"
    hub.answer(inc, unit="E60")                                     # "with the rig": their car comes off
    hub.near_call(hub.ava, P1)
    assert hub.on(inc) is None and hub.on(inc, "E60")
    hub.answer(inc)                                                 # plain "to scene" again
    assert hub.on(inc) and hub.on(inc, "E60")       # their car back; the rig the radio confirmed stays (#1656)


def two_in_it(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.there(inc=inc)
    hub.there(hub.ben, PB, inc=inc)
    assert hub.on(inc, "E60")
    return hub, inc


@pytest.mark.parametrize("first", ["cy", "ben"])
def test_two_in_one_rig_and_one_changes_the_rig_stays(tmp_path, first):
    hub, inc = two_in_it(tmp_path)
    who = [(hub.cy, PC), (hub.ben, PB)]
    one, other_ = who if first == "cy" else who[::-1]
    hub.answer(inc, who=one[0], phone=one[1], status="not_coming")
    assert hub.on(inc, "E60")
    hub.answer(inc, who=other_[0], phone=other_[1], status="not_coming")
    assert hub.on(inc, "E60")                       # confirmed by the radio (#1656): a changed answer takes nothing off


def test_a_drivers_pick_to_the_station_holds_it_too(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.there(inc=inc)
    hub.answer(inc, to="station", unit="E60", who=hub.dee, phone=PD)
    hub.answer(inc, who=hub.cy, phone=PC, status="not_coming")
    assert hub.on(inc, "E60")


def test_not_in_the_rig_takes_it_off_and_it_stays_off(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.there(inc=inc)
    hub.f.say(hub.cy, PC, False)
    assert hub.on(inc, "E60") is None and hub.mine(inc, hub.cy)["state"] == "off"
    hub.turn()
    hub.clock.t += 30
    hub.turn()
    assert hub.on(inc, "E60") is None


def test_not_in_the_rig_leaves_it_for_the_other_one_and_the_last_takes_it(tmp_path):
    hub, inc = two_in_it(tmp_path)
    hub.f.say(hub.cy, PC, False)                                    # (the one who put it on)
    hub.turn()
    assert hub.on(inc, "E60")
    hub.f.say(hub.ben, PB, False)
    assert hub.on(inc, "E60") is None


def test_take_off_never_takes_what_the_board_confirmed(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.there(inc=inc)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.f.say(hub.cy, PC, False)
    assert hub.on(inc, "E60")


def test_scene_rigs_come_in_two_groups_by_the_driver_list(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)

    def offered(group="scene_rigs"):
        return {r["name"] for r in hub.r.responders(inc["id"], hub.cy, PC)["rig_choice"][group]}

    assert offered() >= {"E60", "L31"}
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = 'E60' WHERE email = ?", (CY,))
    assert offered() == {"E60"} and "L31" in offered("scene_others")


def tie_from_before(hub, email=DEE, unit="E60"):
    """A rig tie as it was made before rigs lost theirs (#1503), on a hub that hasn't moved it yet: the code for one
    is still there."""
    hub.cad.driver_lists = False
    post(hub.cad, action="tie", id=person(hub.cad, email), unit=unit)
    hub.cad.driver_lists = True
    hub.cad.settings.move_rig_ties = lambda: None       # (these are about the tied phone itself)


def tied(tmp_path):
    hub = All(tmp_path)
    tie_from_before(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    return hub


def place(hub, north=500.0):
    hub.clock.t += 10
    lat, lon = hub.home
    return hub.cad.rigs.take({"lat": lat + north / 111_000, "lon": lon, "at": hub.clock.t}, DEE, PD)


def test_a_tied_phone_with_the_rig_is_the_rig_and_puts_it_on(tmp_path):
    hub = tied(tmp_path)
    inc = empty(hub)
    assert not hub.cad.rigs.sharing("E60").on
    hub.with_rig(inc, who=hub.dee, phone=PD)
    assert hub.cad.rigs.sharing("E60").on and hub.mine(inc, hub.dee)["state"] == "waiting"
    place(hub)
    assert hub.on(inc, "E60") and "E60" in hub.cad.rigs.positions()
    hub.turn()
    assert hub.mine(inc, hub.dee)["state"] == "on"


@pytest.mark.parametrize("how", ["far", "other phone", "late"])
def test_a_tied_phone_that_cannot_be_in_it_puts_nothing_on(tmp_path, how):
    hub = tied(tmp_path)
    inc = empty(hub)
    hub.with_rig(inc, who=hub.dee, phone="phone-dee-2" if how == "other phone" else PD)
    if how == "late":
        hub.clock.t += 200
    assert hub.cad.rigs.sharing("E60").on == (how == "far")        # only the chosen phone's fresh tap shares
    with pytest.raises(rig.FixRefused):
        place(hub, 40_000 if how == "far" else 500)
    assert hub.on(inc, "E60") is None and "E60" not in hub.cad.rigs.positions()


def test_a_tied_rig_put_on_another_call_takes_the_answer_with_it(tmp_path):
    hub = tied(tmp_path)
    inc = empty(hub)
    hub.with_rig(inc, who=hub.dee, phone=PD)
    place(hub)
    hub.clock.t += 60
    new = other(hub, "E60")
    hub.f.follow_rigs()
    listed = {i["person"]["id"]: i for i in hub.r.responders(new["id"], hub.dee, PD)["items"]}
    mine = listed[hub.dee]
    assert (mine["status"], mine["to"], mine["rig"]["name"], mine["by_hub"]) == ("responding", "scene", "E60", True)
    assert hub.dee not in {i["person"]["id"] for i in hub.r.responders(inc["id"], hub.dee, PD)["items"]}
    hub.cad.rigs.not_in_rig(DEE, PD)
    hub.f.tied_out(DEE, "E60")
    assert hub.dee not in {i["person"]["id"] for i in hub.r.responders(new["id"], hub.dee, PD)["items"]}


@pytest.mark.parametrize("flags", [{"rig_follow": True}, {"chief_cars": True}, {}])
def test_what_each_flag_wires(tmp_path, flags):
    cad, _ = make(tmp_path, tie=False)
    stop = threading.Event()
    stop.set()                                                   # its thread ends at once
    app = SimpleNamespace(mdb=MonitorDb(tmp_path / "hub.sqlite"), cad=cad, _stopping=stop)
    on = {"responders": True, "rig_choice": True, "response_location": True, **flags}
    service = make_responders(SimpleNamespace(cloud_role="hub"), app, Switches(lambda: True, lambda: on),
                              log=lambda m: None)
    assert (service.cars is not None) == bool(flags)
    assert (cad.follow.put_on is not None) == ("rig_follow" in flags)
    assert service.cars is None or service.cars.chiefs == ("chief_cars" in flags)


def test_answering_with_the_same_rig_again_keeps_it_on(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.there(inc=inc)
    a = hub.on(inc, "E60")
    hub.answer(inc, who=hub.cy, phone=PC, unit="E60", eta_s=300)
    hub.turn()
    assert hub.on(inc, "E60")["id"] == a["id"]


def test_not_in_the_rig_from_a_tied_phone_takes_it_off(tmp_path):
    hub = tied(tmp_path)
    inc = empty(hub)
    hub.with_rig(inc, who=hub.dee, phone=PD)
    place(hub)
    assert hub.on(inc, "E60")
    v1 = V1(switches=Switches(lambda: True, lambda: {"rigs": True, "reads": True, "responders": True,
                                                     "rig_choice": True, "response_location": True}),
            cad=hub.cad, resolver=lambda h: Principal(PD, DEE), limits=Limits(clock=lambda: 1.0), log=hub.log.append)
    status, out, _, _ = v1.respond("PUT", "/api/v1/me/rig/phone", "", {}, read=lambda n: b'{"in_rig": false}')
    assert status == 200, out
    assert hub.on(inc, "E60") is None


def shown(hub):
    return "E60" in hub.cad.rigs.positions()


def test_a_tied_phone_too_far_is_told_so_and_a_new_tap_tries_again(tmp_path):
    hub = tied(tmp_path)
    inc = empty(hub)
    hub.with_rig(inc, who=hub.dee, phone=PD)
    with pytest.raises(rig.FixRefused):
        place(hub, 40_000)
    for later in (0, 300):                                          # as long as that answer stands
        hub.clock.t += later
        got = hub.cad.rigs.sharing("E60")
        assert (got.on, got.reason) == (False, "too_far")
    assert hub.on(inc, "E60") is None
    hub.answer(inc, who=hub.dee, phone=PD, status="not_coming")
    hub.with_rig(inc, who=hub.dee, phone=PD)
    assert hub.cad.rigs.sharing("E60").on


def apart(tmp_path):
    """Dee's rig on scene at her call, and her phone twice far from it."""
    hub = tied(tmp_path)
    inc = empty(hub)
    hub.with_rig(inc, who=hub.dee, phone=PD)
    place(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("onscene")})
    hub.clock.t += 300
    for _ in range(2):
        assert not hub.f.tied_asks("E60")
        try:
            place(hub, 5000)
        except rig.FixRefused:
            pass
    return hub, inc


def test_a_tied_phone_apart_from_its_rig_is_asked_once(tmp_path):
    hub, inc = apart(tmp_path)
    assert hub.f.tied_asks("E60") and not shown(hub)
    hub.cad.rigs.choose_phone(DEE, PD)                              # "I'm in the rig"
    assert not hub.f.tied_asks("E60")
    for _ in range(3):
        place(hub, 5000)
    assert shown(hub) and not hub.f.tied_asks("E60")


def test_an_unanswered_question_ends_and_the_hubs_answer_goes(tmp_path):
    hub, inc = apart(tmp_path)
    hub.clock.t += rig.FOLLOW_ASK_S + 1
    assert not hub.f.tied_asks("E60")
    hub.f.follow_rigs()
    with pytest.raises(rig.FixRefused):
        place(hub, 5000)
    assert not shown(hub)


def test_a_tied_phone_that_stayed_when_the_rig_went_on_is_asked(tmp_path):
    hub = tied(tmp_path)
    inc = empty(hub)
    hub.with_rig(inc, who=hub.dee, phone=PD)
    place(hub)
    hub.clock.t += 60
    other(hub, "E60")
    hub.f.follow_rigs()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("enroute")})
    for _ in range(4):
        hub.clock.t += 60
        try:
            place(hub)
        except rig.FixRefused:
            pass
    assert hub.f.tied_asks("E60") and not shown(hub)


# -- one person, one rig: from one call to the next ----------------------------------------------------------------


def onscene(hub, unit="E60"):
    return hub.cad.store.lists.status_for("onscene")


def next_call(tmp_path):
    hub = All(tmp_path)
    first = empty(hub)
    hub.there(inc=first)
    assert hub.on(first, "E60")
    return hub, first, a_call(hub)


@pytest.mark.parametrize("looks", ["follow first", "cars first"])
def test_a_rig_the_radio_confirmed_is_not_moved_by_a_tap_on_the_next_call(tmp_path, looks):
    hub, first, second = next_call(tmp_path)
    hub.with_rig(second, turn=False)
    (hub.turn if looks == "follow first" else hub.cars.turn)()
    hub.near_call()
    assert hub.on(first, "E60") and hub.on(second, "E60") is None      # (#1656: confirmed, as the county's is)
    assert hub.mine(second, hub.cy)["why"] == "busy"


def test_a_confirmed_unit_stays_on_its_call_and_is_busy(tmp_path):
    hub, first, second = next_call(tmp_path)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.with_rig(second)
    hub.near_call()
    assert hub.on(first, "E60") and hub.on(second, "E60") is None
    assert hub.mine(second, hub.cy)["why"] == "busy"


def test_a_withdrawn_answer_leaves_a_rig_the_radio_confirmed(tmp_path):
    hub, first, _ = next_call(tmp_path)
    hub.r.hub_leave(hub.cy, first["id"], str(uid(hub.cad, "E60")), arrived=False)
    hub.turn()
    assert hub.on(first, "E60")


def test_the_putter_said_not_in_the_rig_and_the_other_says_not_coming(tmp_path):
    hub, inc = two_in_it(tmp_path)
    hub.f.say(hub.cy, PC, False)
    hub.answer(inc, who=hub.ben, phone=PB, status="not_coming")
    assert hub.on(inc, "E60")                       # only "Not in the rig" takes back what the pair wrote (#1656)
    hub.f.say(hub.ben, PB, False)


# -- a rig only the full department rule put on ---------------------------------------------------------------------


def assumed_on(hub):
    inc = empty(hub)
    e60 = uid(hub.cad, "E60")
    hub.cad.store.assign(inc["id"], [e60], "x", rule={"at": {e60: hub.clock.t}})
    assert hub.cad.store.unit(e60)["assumed"]
    return inc


@pytest.mark.parametrize("who", ["picked", "tied"])
def test_their_word_makes_an_assumed_rig_firm(tmp_path, who):
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    inc = assumed_on(hub)
    if who == "tied":
        hub.with_rig(inc, who=hub.dee, phone=PD)
        place(hub)
    else:
        hub.there(inc=inc)
    a = hub.on(inc, "E60")
    assert not hub.cad.store.unit(uid(hub.cad, "E60"))["assumed"]
    assert status_of(hub.cad, "E60") == hub.cad.store.lists.status_for("enroute") and a["enroute_at"] is not None
    if who == "tied":
        hub.clock.t += 200
        place(hub)                                              # still its rig: not refused after two minutes
        assert "E60" in hub.cad.rigs.positions()


# -- a put that didn't happen -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("why", rig.PUT_REFUSED)
def test_a_refused_put_leaves_no_phone_in_the_rig(tmp_path, why):
    hub = FollowHub(tmp_path)
    hub.f.put_on = lambda *a: why
    inside(hub)
    assert not hub.f.positions() and hub.mine() is None


@pytest.mark.parametrize("why", rig.PUT_REFUSED)
def test_a_refused_put_leaves_a_tied_phone_out_of_its_rig(tmp_path, why):
    hub = tied(tmp_path)
    other(hub, "E60")                                           # the rig is out on another crew's run
    hub.clock.t += 60
    inc = empty(hub)
    hub.f.put_on = lambda *a: why
    hub.with_rig(inc, who=hub.dee, phone=PD)
    with pytest.raises(rig.FixRefused):
        place(hub)
    assert "E60" not in hub.cad.rigs.positions()


def test_put_says_why_it_put_nothing_on(tmp_path):
    hub = All(tmp_path)
    first = empty(hub)
    hub.cad.dispatch(first["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    inc = a_call(hub)
    hub.yes(hub.cy, PC)
    hub.with_rig(inc, turn=False)
    said = []
    put = hub.cars.put
    hub.f.put_on = lambda *a: said.append(put(*a)) or said[-1]
    hub.near_call(turn=False)
    assert said == ["busy"]


def test_a_direct_mark_that_never_fed_the_rig_is_looked_at_when_it_goes_out(tmp_path, monkeypatch):
    hub = FollowHub(tmp_path)
    hub.f.put_on = None                                         # (nothing puts it on)
    inc = empty(hub)
    hub.yes()
    hub.with_rig(inc)
    hub.at(500)
    assert not hub.f._mark((hub.ava, P1)).get("fed")
    seen = []
    monkeypatch.setattr(hub.f, "_astray", lambda *a: seen.append(a) or True)
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(4000, after=200)
    assert seen and not hub.f.positions()


# -- back to the call it left ---------------------------------------------------------------------------------------


def back(hub, first, second):
    free = hub.cad.store.lists.status_for("free")
    hub.clock.t += 60
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": free})
    hub.clock.t += 60
    hub.cad.store.return_to_incident(first["id"], uid(hub.cad, "E60"), "RS", "x")
    hub.f.turn()


def test_a_rig_sent_back_takes_them_back(tmp_path):
    hub = FollowHub(tmp_path)
    first = inside(hub)
    second = hub.redirect()
    hub.f.turn()
    back(hub, first, second)
    assert hub.mine()["incident_id"] == str(first["id"]) and hub.listed(first)["by_hub"]


def test_a_tied_rig_sent_back_takes_the_answer_back(tmp_path):
    hub = tied(tmp_path)
    first = empty(hub)
    hub.with_rig(first, who=hub.dee, phone=PD)
    place(hub)
    hub.f.follow_rigs()
    hub.clock.t += 60
    second = other(hub, "E60")
    hub.f.follow_rigs()
    back(hub, first, second)
    listed = {i["person"]["id"]: i for i in hub.r.responders(first["id"], hub.dee, PD)["items"]}
    assert listed[hub.dee]["by_hub"] and listed[hub.dee]["status"] == "responding"


# -- answers around a move -------------------------------------------------------------------------------------------


def test_their_own_answer_given_before_the_move_keeps_the_location(tmp_path):
    hub = FollowHub(tmp_path)
    inside(hub)
    hub.clock.t += 30
    new = other(hub)
    hub.seq += 1
    hub.r.set_response(hub.ava, P1, new["id"], {"status": "responding", "to": "station", "seq": hub.seq, "age_s": 0})
    hub.clock.t += 30
    hub.cad.dispatch(new["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.f.turn()
    assert hub.at(3100)["share"] and "E60" in hub.f.positions()


def test_an_answer_by_hand_replaces_the_hubs_even_tapped_before_it(tmp_path):
    hub = FollowHub(tmp_path)
    inside(hub)
    new = hub.redirect()
    hub.f.turn()
    hub.seq += 1
    got = hub.r.set_response(hub.ava, P2, new["id"], {"status": "not_coming", "seq": hub.seq, "age_s": 600})
    assert got["result"] == "applied"


def test_taking_the_hubs_answer_back_moves_the_version(tmp_path):
    hub = FollowHub(tmp_path)
    inside(hub)
    new = hub.redirect()
    hub.f.turn()
    was = hub.r.version()
    hub.r.hub_leave(hub.ava, new["id"], str(uid(hub.cad, "E60")), arrived=False, only_hub=True)
    assert hub.r.version() != was


@pytest.mark.parametrize("how", ["dropped", "share over"])
def test_the_places_kept_to_see_a_rig_move_go_with_the_share(tmp_path, how):
    hub = tied(tmp_path)
    key = (hub.dee, PD)                                         # (a tied phone has no place of its own here)
    hub.f._stay[key] = ("stayed:1", {"lat": 41.0, "lon": -73.7, "at": 1.0})
    if how == "dropped":
        hub.f._drop(lambda who: who == key)
    else:
        hub.f.turn()
    assert key not in hub.f._stay


# -- what a look costs, and the locks ---------------------------------------------------------------------------------


def test_a_look_reads_a_call_once_and_skips_who_names_no_rig(tmp_path, monkeypatch):
    hub = All(tmp_path)
    inc = empty(hub)
    reads = []
    standing = hub.cars._standing
    monkeypatch.setattr(hub.cars, "_standing", lambda card: reads.append(card) or standing(card))
    hub.answer(inc, who=hub.cy, phone=PC, to="station", turn=False)
    hub.cars._put_on()
    assert reads == []
    hub.answer(inc, who=hub.cy, phone=PC, unit="E60", turn=False)
    hub.answer(inc, who=hub.dee, phone=PD, unit="E60", turn=False)
    reads.clear()
    hub.cars._put_on()
    assert reads == [inc["id"]]


def watch(hub, monkeypatch) -> list:
    """What is seen of the two databases' locks taken both ways round."""
    bad = []
    mdb = Watched(hub.mdb._lock)
    cad = Watched(hub.cad.store.lock, before=lambda: mdb.held() and bad.append("the CAD's lock inside the database's"))
    monkeypatch.setattr(hub.mdb, "_lock", mdb)
    monkeypatch.setattr(hub.cad.store, "lock", cad)
    tx = hub.r._tx

    def watched():
        if cad.held():
            bad.append("a transaction under the CAD's lock")
        return tx()

    monkeypatch.setattr(hub.r, "_tx", watched)
    return bad


@pytest.mark.parametrize("who", ["picked", "tied"])
def test_not_in_the_rig_keeps_the_order_of_the_locks(tmp_path, monkeypatch, who):
    """It takes the unit off from a phone's request, not the hub's own look."""
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    inc = empty(hub)
    if who == "tied":
        hub.with_rig(inc, who=hub.dee, phone=PD)
        place(hub)
    else:
        hub.there(inc=inc)
    assert hub.on(inc, "E60")
    bad = watch(hub, monkeypatch)
    if who == "tied":
        hub.cad.rigs.not_in_rig(DEE, PD)
        hub.f.tied_out(DEE, "E60")
    else:
        hub.f.say(hub.cy, PC, False)
    assert hub.on(inc, "E60") is None and not bad, sorted(set(bad))


def test_the_two_locks_are_never_taken_both_ways_round(tmp_path, monkeypatch):
    hub = All(tmp_path)
    tie_from_before(hub, DEE, "L31")
    hub.cad.rigs.choose_phone(DEE, PD)
    bad = watch(hub, monkeypatch)
    first = assumed_on(hub)
    hub.there(inc=first)                                        # firm, on their word
    second = a_call(hub)
    hub.with_rig(second)                                        # along: off the first, on the second
    hub.near_call()
    third = hub.cad.create({"type": "STRU", "address": "300 Example Ave", "lat": CALL[0], "lon": CALL[1], "operator": "x"})
    hub.clock.t += 60
    hub.cad.dispatch(third["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.f.turn()
    hub.f.say(hub.cy, PC, False)
    hub.with_rig(third, who=hub.dee, phone=PD, unit="L31")
    hub.clock.t += 10
    lat, lon = hub.home
    hub.cad.rigs.take({"lat": lat + 500 / 111_000, "lon": lon, "at": hub.clock.t}, DEE, PD)
    hub.cad.rigs.not_in_rig(DEE, PD)
    hub.f.tied_out(DEE, "L31")
    hub.turn()
    assert not bad, sorted(set(bad))


def test_without_rig_follow_their_word_makes_an_assumed_rig_firm_for_good(tmp_path):
    hub = All(tmp_path)
    hub.r.scene = hub.f.following = False
    inc = assumed_on(hub)
    hub.yes()
    hub.answer(inc, "station", "E60", hub.ava, P1)
    hub.house()
    hub.at(400)
    hub.at(700)
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    enroute = hub.cad.store.lists.status_for("enroute")
    assert status_of(hub.cad, "E60") == enroute and not hub.cad.store.unit(uid(hub.cad, "E60"))["assumed"]
    hub.answer(inc, who=hub.ava, phone=P1, status="not_coming")
    hub.turn()
    assert status_of(hub.cad, "E60") == enroute and not hub.cad.store.unit(uid(hub.cad, "E60"))["assumed"]


def test_a_car_put_on_again_after_not_in_the_rig_stays_on(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.cad.rigs.choose_phone(AVA, P1)
    hub.yes()
    hub.answer(inc, who=hub.ava, phone=P1)
    hub.turn()
    assert hub.on(inc)
    hub.clock.t += 5
    hub.cad.rigs.not_in_rig(AVA, P1)
    hub.f.tied_out(AVA, CAR)
    hub.turn()
    assert hub.on(inc) is None
    hub.clock.t += 5
    hub.answer(inc, who=hub.ava, phone=P1)
    for _ in range(3):
        hub.clock.t += 5
        hub.turn()
    assert hub.on(inc) and hub.mine(inc, hub.ava)["state"] == "on"


@pytest.mark.parametrize("how", ["the commit fails", "a person took it off first"])
def test_only_what_the_write_cleared_is_marked_as_the_apps_taking_off(tmp_path, monkeypatch, how):
    hub, me, first = riding(tmp_path, "picked")
    aid = hub.on(first, "E60")["id"]
    second = a_call(hub)
    assign = hub.cad.store.assign

    def broken(iid, units, operator="", **kw):
        if how == "the commit fails":
            kw["app"].update(aid=999, cleared=[aid])            # (set inside the write, which then rolls back)
            raise OosLocked("E60", "OS", 0)                 # (any failure of the write)
        hub.cad.unit_status(units[0], {"status": hub.cad.store.lists.status_for("free"), "operator": "x"})
        return assign(iid, units, operator, **kw)

    monkeypatch.setattr(hub.cad.store, "assign", broken)
    hub.clock.t += 30
    hub.with_rig(second, turn=False)
    sends(hub, "picked")
    assert not hub.mdb.db.execute("SELECT 1 FROM responder_units WHERE aid = ? AND took = 1", (aid,)).fetchone()


def manned(hub):
    """`manning` as well, with two on duty at the rig's firehouse who can drive it. -> what it says of E60 now."""
    kept = hub.cad.manning = Manning(hub.r, hub.cad, hub.f, area=False)
    house = next(f["id"] for f in hub.cad.firehouses if f["name"] == "PCFD Headquarters")
    for p in (hub.ben, hub.ava):
        hub.cad.settings.post("driver_lists", {"action": "add", "id": int(p), "unit": "E60", "operator": "x"})
        hub.r.set_duty(p, "d" + p, {"on": True, "place": house, "seq": 1, "age_s": 0})

    def say():
        hub.clock.t += 30
        hub.turn()
        kept.turn()
        got = kept.current().get(str(uid(hub.cad, "E60")))
        return got and (got["state"], sorted(x["id"] for x in got.get("by", [])))
    return say


@pytest.mark.parametrize("who", ["picked", "tied"])
def test_manning_and_rig_follow_agree_about_with_the_rig_and_not_in_it(tmp_path, who):
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    me = (hub.dee, PD) if who == "tied" else (hub.cy, PC)
    say = manned(hub)
    before = say()
    assert before == ("could_be", sorted([hub.ava, hub.ben]))
    inc = empty(hub)
    if who == "picked":
        hub.yes(*me)
    hub.with_rig(inc, who=me[0], phone=me[1])
    sends(hub, who)
    assert hub.on(inc, "E60") and say() is None                     # out with them: nobody's to man
    not_in(hub, me, who)
    assert hub.on(inc, "E60") is None and say() == before           # it never left
    assert me[0] in hub.cad.manning._not_in()


def test_an_answer_the_hub_wrote_does_not_take_back_not_in_the_rig(tmp_path):
    hub = All(tmp_path)
    say = manned(hub)
    inc = empty(hub)
    hub.cad.manning.not_in(hub.ben, "E60")
    assert say() == ("could_be", [hub.ava])
    hub.clock.t += 5
    hub.r.hub_answer(hub.ben, inc["id"], {"id": str(uid(hub.cad, "E60")), "name": "E60"})
    assert hub.cad.manning._not_in() == {hub.ben: {"E60"}}


def test_a_lock_taken_before_the_watch_is_still_freed():
    lock = threading.Lock()
    lock.acquire()
    Watched(lock).release()
    assert not lock.locked()


# -- from one call to the next: all or nothing ------------------------------------------------------------------------


def riding(tmp_path, who):
    """E60 put on a call by the app, and its phone there for several places."""
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    me = (hub.dee, PD) if who == "tied" else (hub.cy, PC)
    first = empty(hub)
    hub.with_rig(first, who=me[0], phone=me[1])
    if who == "picked":
        hub.yes(*me)
    for _ in range(3):
        sends(hub, who)
    hub.turn()
    assert hub.on(first, "E60")
    return hub, me, first


def sends(hub, who, north=500.0):
    """One place from the phone, and the hub's looks after it. -> the answer, None: refused."""
    try:
        got = place(hub, north) if who == "tied" else hub.near_call(north=north, turn=False)
    except rig.FixRefused:
        got = None
    hub.turn()
    return got


def served(hub) -> bool:
    return "E60" in (hub.cad.rigs.positions() if hub.cad.rigs.phone_of("E60") else hub.f.positions())


@pytest.mark.parametrize("who", ["picked", "tied"])
def test_after_several_places_a_tap_on_the_next_call_leaves_the_confirmed_rig(tmp_path, who):
    hub, me, first = riding(tmp_path, who)
    second = a_call(hub)
    hub.with_rig(second, who=me[0], phone=me[1])
    sends(hub, who)
    sends(hub, who)
    assert hub.on(first, "E60") and hub.on(second, "E60") is None
    assert hub.mine(second, me[0])["why"] == "busy" and served(hub)          # still in it on the first (#1656)


@pytest.mark.parametrize("who", ["picked", "tied"])
@pytest.mark.parametrize("why", ["too_late", "call_over"])
def test_a_call_that_does_not_take_the_rig_changes_nothing(tmp_path, who, why):
    hub, me, first = riding(tmp_path, who)
    a = hub.on(first, "E60")
    second = a_call(hub)
    if why == "call_over":
        with hub.cad.store.tx() as db:
            db.execute("UPDATE incidents SET status = 'queued' WHERE id = ?", (second["id"],))
    hub.with_rig(second, who=me[0], phone=me[1], age=600 if why == "too_late" else 0)
    sends(hub, who)
    sends(hub, who)
    assert hub.on(second, "E60") is None and hub.on(first, "E60")["id"] == a["id"]
    # (a queued card isn't over: the person is told only that the rig isn't on it)
    assert hub.mine(second, me[0]).get("why") == (why if why == "too_late" else None) and served(hub)
    assert me[0] in {i["person"]["id"] for i in hub.r.responders(first["id"], *me)["items"]}
    assert hub.on(first, "E60") and status_of(hub.cad, "E60") == hub.cad.store.lists.status_for("enroute")


def test_after_the_rigs_share_has_ended_a_new_tap_starts_again(tmp_path):
    hub, me, first = riding(tmp_path, "picked")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("free")})
    hub.clock.t += 3600
    second = a_call(hub)
    hub.with_rig(second)
    sends(hub, "picked")
    assert hub.on(second, "E60")


# -- after "Not in the rig" -------------------------------------------------------------------------------------------


def not_in(hub, me, who):
    if who == "tied":
        hub.cad.rigs.not_in_rig(DEE, PD)
        hub.f.tied_out(DEE, "E60")
    else:
        hub.f.say(*me, False)
    hub.turn()


def test_the_app_may_put_it_on_that_call_again_after_not_in_the_rig(tmp_path):
    hub, me, first = riding(tmp_path, "picked")
    not_in(hub, me, "picked")
    assert hub.on(first, "E60") is None
    hub.there(hub.ben, PB, inc=first)
    assert hub.on(first, "E60") and hub.mine(first, hub.ben)["state"] == "on"


def test_a_dispatchers_take_off_still_blocks(tmp_path):
    hub, me, first = riding(tmp_path, "picked")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.store.lists.status_for("free")})
    hub.there(hub.ben, PB, inc=first)
    assert hub.on(first, "E60") is None and hub.mine(first, hub.ben)["why"] == "removed"


@pytest.mark.parametrize("who", ["picked", "tied"])
@pytest.mark.parametrize("how", ["not in the rig", "not coming", "not coming, radio first"])
def test_a_rig_made_firm_by_their_word_is_assumed_again_without_it(tmp_path, who, how):
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    me = (hub.dee, PD) if who == "tied" else (hub.cy, PC)
    inc = assumed_on(hub)
    before = status_of(hub.cad, "E60")
    a = hub.on(inc, "E60")
    hub.with_rig(inc, who=me[0], phone=me[1])
    if who == "picked":
        hub.yes(*me)
    sends(hub, who)
    assert not hub.cad.store.unit(uid(hub.cad, "E60"))["assumed"]
    if how.endswith("radio first"):
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    if how == "not in the rig":
        not_in(hub, me, who)
    else:
        hub.answer(inc, who=me[0], phone=me[1], status="not_coming")
    kept = how != "not in the rig"                  # (#1656: confirmed, so only that takes it back)
    assert hub.on(inc, "E60")["id"] == a["id"]
    assert hub.cad.store.unit(uid(hub.cad, "E60"))["assumed"] is not kept
    assert status_of(hub.cad, "E60") == (hub.cad.store.lists.status_for("enroute") if kept else before)


# -- a rig already out ------------------------------------------------------------------------------------------------


def test_one_whose_word_put_the_rig_on_is_not_dropped_for_being_far(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.yes(hub.cy, PC)
    hub.with_rig(inc)
    for _ in range(4):
        got = sends(hub, "picked", north=4500)
    assert served(hub) and not got.get("ask")


def test_yes_to_the_question_brings_them_back(tmp_path):
    hub = FollowHub(tmp_path)
    hub.f.put_on = None
    inc = empty(hub)
    hub.yes()
    hub.with_rig(inc)
    hub.at(500)
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    got = hub.at(4500, after=200)
    assert got["ask"] and not hub.f.positions()
    hub.f.say(hub.ava, P1, True)
    hub.at(4500, after=60)
    got = hub.at(4500, after=60)
    assert not got["ask"] and "E60" in hub.f.positions()


# -- busy -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["picked", "tied"])
@pytest.mark.parametrize("north", [500.0, 4500.0])
def test_a_rig_out_on_another_call_is_not_served_until_they_say_they_are_in_it(tmp_path, who, north):
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    me = (hub.dee, PD) if who == "tied" else (hub.cy, PC)
    first = empty(hub)
    hub.cad.dispatch(first["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.clock.t += 60
    inc = a_call(hub)
    if who == "picked":
        hub.yes(*me)
    hub.with_rig(inc, who=me[0], phone=me[1])
    sends(hub, who, north)
    sends(hub, who, north)
    asks = lambda: hub.f.tied_asks("E60") if who == "tied" else bool(hub.f.my_rig(*me).get("ask"))
    assert asks() and not served(hub) and hub.on(inc, "E60") is None
    if who == "tied":
        hub.cad.rigs.choose_phone(DEE, PD)
    else:
        hub.f.say(*me, True)
    sends(hub, who, north)
    sends(hub, who, north)
    assert served(hub) and not asks()


# -- cost -------------------------------------------------------------------------------------------------------------


def test_a_look_reads_the_units_once_however_many_answer(tmp_path, monkeypatch):
    hub = All(tmp_path)
    inc = empty(hub)
    for who, phone in ((hub.cy, PC), (hub.dee, PD), (hub.ben, PB)):
        hub.answer(inc, who=who, phone=phone, unit="E60", turn=False)
    hub.cars.turn()
    reads = []
    units = hub.cad.store.units
    monkeypatch.setattr(hub.cad.store, "units", lambda *a: reads.append(1) or units(*a))
    hub.cars._put_on()
    assert len(reads) <= 2                                      # the board's, and the rigs' own


# -- any order -------------------------------------------------------------------------------------------------------


REFUSALS = 10                # (the least twenty seeds must reach)


def any_order(tmp_path, who, seed) -> tuple[int, int]:
    """One run of taps, places and the board in the seed's order, checking what must hold at every step. -> how often
    the app moved the rig from one call to another, and how often a tap was refused with the rig still on the other.
    Even seeds start in the rig on the first call; odd ones from nothing."""
    r = random.Random(seed)
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    me = (hub.dee, PD) if who == "tied" else (hub.cy, PC)
    e60 = uid(hub.cad, "E60")
    free = hub.cad.store.lists.status_for("free")
    if seed % 2:
        calls = [assumed_on(hub) if r.random() < 0.25 else empty(hub), a_call(hub)]
    else:
        calls = [empty(hub), a_call(hub)]
        if seed % 4 == 0:                                       # one a person took it off: it refuses the rig
            hub.cad.dispatch(calls[1]["id"], {"unit_ids": [e60], "operator": "x"})
            hub.cad.unit_status(e60, {"status": free, "operator": "x"})
    if who == "picked":
        hub.yes(*me)
    store, done, moves, refused = hub.cad.store, [], 0, 0
    if not seed % 2:
        hub.with_rig(calls[0], who=me[0], phone=me[1])
        for _ in range(3):
            sends(hub, who)
        hub.turn()

    def rows():
        paired = {r[0] for r in hub.r._rows("SELECT aid FROM responder_units WHERE why = 'pair'")}
        return {x["id"]: {**x, "paired": x["id"] in paired} for x in store.q(
            f"SELECT a.id, a.incident_id, {app_only('a')} AS app, {assumed('a')} AS maybe FROM assignments a WHERE "
            "a.unit_id = ? AND a.cleared_at IS NULL", (e60,))}

    def board(what):
        try:
            what()
        except CadError:
            pass                                                # (the board refuses it: nothing to check)

    def act(op, inc):
        if op == "tap":
            try:
                hub.with_rig(inc, who=me[0], phone=me[1], turn=False, age=600 if r.random() < 0.15 else 0)
            except R.CallClosed:
                pass
        elif op == "place":
            sends(hub, who, r.choice([0.0, 500.0, 2500.0, 40_000.0]))
        elif op == "not in":
            if hub.f.my_rig(*me) is not None if who == "picked" else True:
                not_in(hub, me, who)
        elif op == "not coming":
            hub.answer(inc, who=me[0], phone=me[1], status="not_coming", turn=False)
        elif op == "put on":
            board(lambda: hub.cad.dispatch(inc["id"], {"unit_ids": [e60], "operator": "x"}))
        elif op == "take off":
            board(lambda: hub.cad.unit_status(e60, {"status": store.lists.status_for("free"), "operator": "x"}))
        elif op == "radio":
            board(lambda: hub.cad.unit_status(e60, {"status": r.choice(["RS", store.lists.status_for("onscene")]),
                                                    "operator": "radio"}))
        elif op == "out of service":
            board(lambda: hub.cad.unit_status(e60, {"status": store.lists.status_for("oos"), "operator": "x"}))
            board(lambda: hub.cad.unit_status(e60, {"status": store.lists.status_for("free"), "operator": "x"}))
        elif op == "follow":
            hub.f.turn()
        elif op == "cars":
            hub.cars.turn()
        elif op == "tap and go":                                # a tap, then the places that carry it out
            act("tap", inc)
            sends(hub, who)
            sends(hub, who)

    ops = ["tap and go"] * 8 + ["tap"] * 2 + ["place"] * 4 + ["follow", "cars"] * 2 + ["not in", "not coming", "put on", "take off", "radio",
                                                                  "out of service"]
    gone = set()                                                # calls they said they are not coming to in it
    for _ in range(16):
        op, inc = r.choice(ops), r.choice(calls)
        before = rows()
        hub.clock.t += r.choice([1, 20, 60])
        done.append((op, inc["id"]))
        act(op, inc)
        now = rows()
        assert len(now) <= 1, done                              # one call
        if op in ("not in", "not coming"):
            gone |= {c["id"] for c in calls} if op == "not in" else {inc["id"]}
        if before and now and {x["incident_id"] for x in before.values()} != {x["incident_id"] for x in now.values()} \
                and any(x["app"] for x in now.values()):
            moves += 1
        if op == "tap and go" and before and now.keys() == before.keys() \
                and inc["id"] not in {x["incident_id"] for x in now.values()} and hub.mine(inc, me[0]) \
                and hub.mine(inc, me[0])["state"] == "not_put":
            refused += 1
        if op in ("place", "follow", "cars", "tap and go") and not now:       # a move that didn't happen takes nothing off
            assert not [x for x in before.values() if x["app"] and x["incident_id"] not in gone], ("off both", done)
        for aid, was in before.items():
            firm = not was["app"] and not was["maybe"]
            if firm and op not in ("put on", "take off", "radio", "out of service") \
                    and not (op == "not in" and was["paired"]):         # (what the pair wrote comes off, #1656)
                assert aid in now, ("a confirmed unit taken off", done)
        if served(hub):
            mine = hub.f._mark(me) or {}
            tied_mark = hub.cad.rigs._marks().get(str(e60)) or {}
            assert (tied_mark.get("counts") if who == "tied" else mine.get("in_rig")), ("served with nobody in it", done)
    for inc in calls:
        try:
            hub.answer(inc, who=me[0], phone=me[1], status="not_coming")
        except R.CallClosed:
            pass
    hub.turn()
    hub.turn()
    assert not [x for x in rows().values() if x["app"]], ("left on with nobody in it", done)
    return moves, refused


@pytest.mark.parametrize("who", ["picked", "tied"])
@pytest.mark.parametrize("block", range(3))
def test_taps_places_and_the_board_in_any_order(tmp_path, who, block):
    """What must hold whatever comes first. A seed that fails replays; each twenty must get somewhere."""
    moves = refused = 0
    for seed in range(block * 20, block * 20 + 20):
        (tmp_path / str(seed)).mkdir()
        try:
            m, n = any_order(tmp_path / str(seed), who, seed)
        except AssertionError as e:
            raise AssertionError(f"seed {seed}: {e}") from None
        moves, refused = moves + m, refused + n
    assert not moves and refused >= REFUSALS, (moves, refused)        # (#1656: a confirmed rig is never tapped away)


@pytest.mark.parametrize("who", ["picked", "tied"])
def test_a_call_that_refuses_inside_the_write_leaves_the_rig_where_it_is(tmp_path, who):
    """A person took it off the second call: only the write itself finds that, and by then nothing may be off the
    first."""
    hub = tied(tmp_path) if who == "tied" else All(tmp_path)
    me = (hub.dee, PD) if who == "tied" else (hub.cy, PC)
    second, first = a_call(hub), a_call(hub)
    e60 = uid(hub.cad, "E60")
    hub.cad.dispatch(second["id"], {"unit_ids": [e60], "operator": "x"})
    hub.cad.unit_status(e60, {"status": hub.cad.store.lists.status_for("free"), "operator": "x"})
    hub.with_rig(first, who=me[0], phone=me[1])
    if who == "picked":
        hub.yes(*me)
    for _ in range(3):
        sends(hub, who)
    hub.turn()
    a = hub.on(first, "E60")
    assert a
    hub.clock.t += 30
    hub.with_rig(second, who=me[0], phone=me[1])
    sends(hub, who)
    sends(hub, who)
    assert hub.mine(second, me[0])["why"] == "busy"          # (#1656: the first is confirmed; nothing to move)
    assert hub.on(second, "E60") is None and hub.on(first, "E60")["id"] == a["id"]
    assert status_of(hub.cad, "E60") == hub.cad.store.lists.status_for("enroute")



def test_the_any_order_test_reaches_what_it_is_for(tmp_path):
    """Its guard: a plain run of the same steps does put the rig on, serve it and move it."""
    hub, me, first = riding(tmp_path, "picked")
    assert served(hub)
    second = a_call(hub)
    hub.with_rig(second)
    sends(hub, "picked")
    assert hub.on(second, "E60") is None and hub.mine(second, me[0])["why"] == "busy"


def test_to_station_naming_no_rig_stands_for_their_own_unit_at_its_firehouse(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    station = hub.f._unit(str(uid(hub.cad, "E60")))["station"]
    site = next(s for s in hub.r._sites() if s["name"] == station)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET primary_unit = 'E60' WHERE email = ?", (CY,))
        hub.cad.store.rev += 1
    hub.answer(inc, to="station", who=hub.cy, phone=PC, place=site["id"])
    assert hub.f.picks()[hub.cy]["rig"] == str(uid(hub.cad, "E60"))
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = '' WHERE email = ?", (CY,))     # not one they drive
        hub.cad.store.rev += 1
    assert hub.cy not in hub.f.picks()


@pytest.mark.parametrize("version,shared", [(1, False), (2, True)])
def test_the_rig_left_without_them_and_they_are_shown_only_to_the_new_wording(tmp_path, version, shared):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.f.consent(hub.cy, PC, True, version)
    hub.answer(inc, to="station", unit="E60", who=hub.cy, phone=PC)
    hub.near_call(north=0.0)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
    hub.near_call(north=0.0)
    hub.clock.t += rig.FOLLOW_ASK_S
    hub.near_call(north=0.0)
    mine = hub.f.my_rig(hub.cy, PC)
    assert mine["left_behind"] is True and mine["share"] is shared
    assert hub.cad.positions().get("E60") is None                       # never the rig's place
    hub.f.consent(hub.cy, PC, False)
    assert not (hub.f.my_rig(hub.cy, PC) or {}).get("left_behind")


def behind(hub, inc, who=None, phone=PC, version=2, north=0.0):
    """Their "to the station" for E60, the rig out without them, long enough ago."""
    who = who or hub.cy
    hub.f.consent(who, phone, True, version)
    hub.answer(inc, to="station", unit="E60", who=who, phone=phone)
    hub.near_call(who, phone, north=north)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
    hub.near_call(who, phone, north=north)
    hub.clock.t += rig.FOLLOW_ASK_S
    hub.near_call(who, phone, north=north)
    return hub.f.my_rig(who, phone)


def is_behind(hub, who=None, phone=PC):
    return bool((hub.f.my_rig(who or hub.cy, phone) or {}).get("left_behind"))


def test_a_firehouse_reached_after_leaving_one_ends_it(tmp_path):
    hub = All(tmp_path)
    assert behind(hub, empty(hub))["left_behind"] is True
    hub.near_call(north=600.0)
    assert is_behind(hub)
    hub.clock.t += 60
    hub.near_call(north=0.0)
    assert not is_behind(hub) and hub.f.people() == []


@pytest.mark.parametrize("status,to,unit", [("arrived", "station", None), ("responding", "station", "E60"),
                                            ("responding", "scene", "E60"), ("not_coming", None, None)])
def test_any_newer_answer_ends_it(tmp_path, status, to, unit):
    hub = All(tmp_path)
    inc = empty(hub)
    assert behind(hub, inc)["left_behind"] is True
    hub.clock.t += 5
    hub.answer(inc, to=to, unit=unit, who=hub.cy, phone=PC, status=status)
    assert not is_behind(hub)


def test_in_the_rig_after_all_takes_it_back(tmp_path):
    hub = All(tmp_path)
    assert behind(hub, empty(hub))["left_behind"] is True
    hub.f.say(hub.cy, PC, True)
    assert not is_behind(hub) and hub.f.my_rig(hub.cy, PC)["unit_id"] == str(uid(hub.cad, "E60"))
    hub.clock.t += rig.FOLLOW_ASK_S
    hub.near_call(north=0.0)
    assert not is_behind(hub)


def test_not_in_the_rig_while_left_behind(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    assert behind(hub, inc)["left_behind"] is True
    hub.f.say(hub.cy, PC, False)
    assert not is_behind(hub)
    assert hub.f.not_in(hub.cy, uid(hub.cad, "E60"), inc["id"])


def test_two_people_left_behind_each_have_their_own_end(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    both = ((hub.cy, PC), (hub.dee, PD))
    for who, phone in both:
        hub.f.consent(who, phone, True, 2)
        hub.answer(inc, to="station", unit="E60", who=who, phone=phone)
        hub.near_call(who, phone, north=0.0)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
    for pause in (0, rig.FOLLOW_ASK_S):
        hub.clock.t += pause
        for who, phone in both:
            hub.near_call(who, phone, north=0.0)
    assert is_behind(hub) and is_behind(hub, hub.dee, PD)
    hub.f.say(hub.cy, PC, False)
    assert not is_behind(hub) and is_behind(hub, hub.dee, PD)


def test_a_swapped_rig_leaves_them_as_they_were_left(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    assert behind(hub, inc)["left_behind"] is True
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.eta.quarters_status, "incident_id": inc["id"]})
    hub.cad.store.assign(inc["id"], [uid(hub.cad, "L31")], "x")
    assert hub.f.my_rig(hub.cy, PC)["name"] == "E60" and is_behind(hub)
    assert hub.cad.positions().get("L31") is None


def test_left_behind_is_kept_across_a_handover_and_places_are_not(tmp_path):
    hub = All(tmp_path)
    assert behind(hub, empty(hub))["left_behind"] is True
    other_hub = Follow(hub.r, hub.cad)
    assert other_hub.my_rig(hub.cy, PC)["left_behind"] is True and other_hub.people() == []


def test_the_first_wording_is_never_listed_left_behind_without_a_fix(tmp_path):
    hub = All(tmp_path)
    assert behind(hub, empty(hub), version=1)["share"] is False
    assert hub.f.people() == []


def test_a_later_yes_from_a_hub_without_wordings_is_the_first_wording(tmp_path):
    hub = All(tmp_path)
    hub.f.consent(hub.cy, PC, True, 2)
    assert hub.f.wording(hub.cy, PC) == 2
    with hub.mdb._lock:                                  # (as that hub would write a no and then a yes)
        hub.mdb.db.execute("UPDATE responder_rig_sharing SET acted_at = acted_at + 100 WHERE person = ?", (hub.cy,))
        hub.mdb.db.commit()
    assert hub.f.wording(hub.cy, PC) == 1


def plain(hub):
    """Cy as somebody who was never asked where they are: no rank, no driving, no drivers list."""
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = '', rank = '', quals = '' WHERE email = ?", (CY,))


def old_app(hub, who=None, phone=PC):
    return hub.f.sharing_fields(who or hub.cy, phone).get("rig_sharing")


def new_app(hub, who=None, phone=PC):
    said = hub.f.sharing_fields(who or hub.cy, phone).get("sharing_wording")
    return said and (said["asks"], said["has"])


@pytest.mark.parametrize("who", ["a driver", "an officer", "a driver's list alone"])
def test_an_older_app_sees_what_it_did_for_somebody_already_asked(tmp_path, who):
    hub = All(tmp_path)
    with hub.cad.store.tx() as db:
        if who == "an officer":
            db.execute("UPDATE operators SET rigs = '' WHERE email = ?", (CY,))
        if who == "a driver's list alone":
            db.execute("UPDATE operators SET rank = '' WHERE email = ?", (CY,))
    assert (old_app(hub), new_app(hub)) == ("unasked", (2, 0))
    hub.f.consent(hub.cy, PC, True)                                     # the old wording
    assert (old_app(hub), new_app(hub)) == ("on", (2, 1))
    hub.f.consent(hub.cy, PC, True, 2)
    assert (old_app(hub), new_app(hub)) == ("on", None)
    hub.f.consent(hub.cy, PC, False, 2)
    assert (old_app(hub), new_app(hub)) == ("off", None)


def test_somebody_never_asked_before_is_asked_only_by_the_new_app(tmp_path):
    hub = All(tmp_path)
    plain(hub)
    assert hub.r.rigs.may(hub.cy) and (old_app(hub), new_app(hub)) == (None, (2, 0))
    hub.f.consent(hub.cy, PC, True)                     # a yes to the old wording: theirs was never that question
    assert (old_app(hub), new_app(hub)) == (None, (2, 1)) and hub.f._stand(hub.cy, PC) is None
    hub.f.consent(hub.cy, PC, True, 2)
    assert (old_app(hub), new_app(hub)) == ("on", (2, 2))
    hub.f.consent(hub.cy, PC, False, 2)
    assert (old_app(hub), new_app(hub)) == (None, (2, 2))               # said no to it: not asked again
    hub.f.consent(hub.cy, PC, True)
    hub.f.consent(hub.cy, PC, False)                                    # ... nor after a no to the old words
    assert (old_app(hub), new_app(hub)) == (None, (2, 2))


def test_an_old_yes_that_stays_goes_on_covering_what_it_said(tmp_path):
    """The app lets them keep sharing as it was and sends nothing: the way to the firehouse and the rig's place."""
    hub = All(tmp_path)
    inc = empty(hub)
    hub.f.consent(hub.cy, PC, True)
    hub.answer(inc, to="station", unit="E60", who=hub.cy, phone=PC)
    assert hub.near_call(north=2000.0)["share"] is True
    assert [x["lat"] is not None for x in hub.f.people()] == [True]
    hub.clock.t += 120
    for _ in range(2):
        hub.near_call(north=20.0)
        hub.clock.t += 30
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
    hub.near_call(north=400.0)
    hub.clock.t += 20
    hub.near_call(north=700.0)
    assert hub.f.my_rig(hub.cy, PC)["phase"] == "in_rig" and "E60" in hub.cad.positions()
    assert (old_app(hub), new_app(hub)) == ("on", (2, 1))


def test_crews_with_the_rig_is_never_noted_as_having_put_it_on(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = '' WHERE email = ?", (CY,))
    hub.there(inc=inc)
    mark = hub.f._mark((hub.cy, PC))
    assert mark["in_rig"] and not mark.get("put") and hub.on(inc, "E60") is None


# -- the ends of the way there (#1503) --------------------------------------------------------------------------------


def stands(hub, metres, minutes=0.0, who=None, phone=PC):
    """A fix `metres` south of the call (away from every firehouse from 300 m on), `minutes` after the last one."""
    hub.clock.t += (minutes or 2) * 60                                   # (no faster than a car)
    return hub.f.take(who or hub.cy, phone, {"lat": CALL[0] - metres / 111_000, "lon": CALL[1], "at": hub.clock.t})


def shown_places(hub):
    return [(x["lat"] is not None, bool(x.get("left_behind"))) for x in hub.f.people()]


def on_the_way(hub, inc, behind_first):
    """Cy, never seen at the firehouse, on the way; with behind_first the rig has left without them."""
    hub.f.consent(hub.cy, PC, True, 2)
    hub.answer(inc, to="station", unit="E60", who=hub.cy, phone=PC)
    stands(hub, 3000)
    if behind_first:
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
        hub.f._rigs_at = (hub.clock.t, {"E60": {"lat": CALL[0], "lon": CALL[1]}})    # the rig, by its own location
        stands(hub, 2900)
        hub.clock.t += rig.FOLLOW_ASK_S
        hub.f._rigs_at = (hub.clock.t + 3600, hub.f._rigs_at[1])
        stands(hub, 2800)
        assert is_behind(hub)
    assert shown_places(hub) == [(True, behind_first)]


@pytest.mark.parametrize("end", ["at the scene", "home near the scene"])
def test_an_ended_left_behind_share_stands_for_that_answer_with_no_mark(tmp_path, end):
    hub = All(tmp_path)
    inc = empty(hub)
    on_the_way(hub, inc, True)
    assert hub.f._mark((hub.cy, PC)) is None
    if end == "at the scene":
        assert stands(hub, 100)["share"] is False
    else:
        stands(hub, 300)
        assert stands(hub, 300, minutes=3)["share"] is True               # a stop in traffic ends nothing
        assert stands(hub, 320, minutes=3)["share"] is False
    for metres in (300, 2000, 100):                                        # nothing starts it again
        assert stands(hub, metres)["share"] is False and hub.f.people() == [] and hub.f.my_rig(hub.cy, PC) is None
    hub.clock.t += 30
    hub.answer(inc, to="station", unit="E60", who=hub.cy, phone=PC)        # a new answer of their own does
    assert stands(hub, 3000)["share"] is True


def test_left_behind_and_not_yet_300_m_on_they_are_hidden_not_ended(tmp_path):
    hub = All(tmp_path)
    on_the_way(hub, empty(hub), True)                                       # left behind 2800 m from the call
    for _ in range(3):
        assert stands(hub, 2800, minutes=4)["share"] is True
    assert shown_places(hub) == [(False, True)]
    stands(hub, 2400)
    assert shown_places(hub) == [(True, True)]                              # moving again: shown
    assert stands(hub, 2400, minutes=4)["share"] is True
    assert stands(hub, 2400, minutes=4)["share"] is False                  # now a stop ends it


def test_im_in_the_rig_starts_an_ended_way_there_again(tmp_path):
    hub = All(tmp_path)
    on_the_way(hub, empty(hub), True)
    assert stands(hub, 100)["share"] is False
    hub.f.say(hub.cy, PC, True)
    assert hub.f.my_rig(hub.cy, PC)["unit_id"] == str(uid(hub.cad, "E60"))


@pytest.mark.parametrize("where", ["at home", "passing the scene"])
def test_on_the_way_to_the_station_a_stop_or_the_scene_only_hides_the_place(tmp_path, where):
    hub = All(tmp_path)
    inc = empty(hub)
    hub.f.consent(hub.cy, PC, True, 2)
    hub.answer(inc, to="station", unit="E60", who=hub.cy, phone=PC)
    if where == "at home":
        for _ in range(4):                                                   # ten minutes before they leave
            assert stands(hub, 2000, minutes=2.5)["share"] is True
        assert shown_places(hub) == [(False, False)]
        stands(hub, 1500)
        assert shown_places(hub) == [(True, False)]
    else:
        stands(hub, 1500)
        assert stands(hub, 100)["share"] is True and shown_places(hub) == [(False, False)]
        stands(hub, 600)
        assert shown_places(hub) == [(True, False)]
    hub.clock.t += 120
    for _ in range(2):                                                       # they arrive: it counts in full
        hub.near_call(north=20.0)
        hub.clock.t += 30
    assert hub.f._mark((hub.cy, PC))["seen"]
    hub.near_call(north=20.0)
    assert hub.f.my_rig(hub.cy, PC)["phase"] == "at_firehouse"
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
    hub.near_call(north=400.0)
    hub.clock.t += 20
    hub.near_call(north=700.0)
    assert hub.f.my_rig(hub.cy, PC)["phase"] == "in_rig" and "E60" in hub.cad.positions()


@pytest.mark.parametrize("end", ["the sharing taken back and given again", "the hour"])
def test_every_end_of_being_left_behind_stands(tmp_path, end):
    hub = All(tmp_path)
    inc = empty(hub)
    on_the_way(hub, inc, True)
    if end == "the hour":
        hub.clock.t += 3700
    else:
        hub.f.consent(hub.cy, PC, False, 2)
        hub.clock.t += 10
        hub.f.consent(hub.cy, PC, True, 2)
    assert stands(hub, 2000)["share"] is False and hub.f.people() == []


def test_a_firehouse_after_leaving_one_stands_too(tmp_path):
    hub = All(tmp_path)
    assert behind(hub, empty(hub))["left_behind"] is True
    hub.near_call(north=600.0)
    hub.clock.t += 60
    hub.near_call(north=0.0)
    assert not is_behind(hub) and hub.f.my_rig(hub.cy, PC) is None
    hub.near_call(north=600.0)
    assert hub.f.people() == [] and hub.f.my_rig(hub.cy, PC) is None


def test_nothing_newer_for_five_minutes_shows_no_place(tmp_path):
    hub = All(tmp_path)
    on_the_way(hub, empty(hub), False)
    hub.clock.t += 301
    assert [x for x in hub.f.people() if x["lat"] is not None] == []


def test_im_in_the_rig_while_left_behind_is_said_as_at_any_other_time(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    on_the_way(hub, inc, True)
    told = []
    hub.cad.manning = SimpleNamespace(in_rig=lambda p, u: told.append((p, u)), not_in=lambda p, u: None)
    hub.f.say(hub.cy, PC, True)
    mark = hub.f._mark((hub.cy, PC))
    assert mark["in_rig"] and mark["why"] == "their_word" and mark["fed"] and told == [(hub.cy, "E60")]
    assert hub.f.my_rig(hub.cy, PC)["phase"] == "in_rig" and not is_behind(hub)


@pytest.mark.parametrize("how", ["off the boards", "out of service"])
def test_a_shown_unit_that_cant_be_taken_falls_back_to_one_they_drive(tmp_path, how):
    hub = All(tmp_path)
    inc = empty(hub)
    station = hub.f._unit(str(uid(hub.cad, "E60")))["station"]
    site = next(s for s in hub.r._sites() if s["name"] == station)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET primary_unit = ?, rigs = 'E60' WHERE email = ?",
                   ("ZZ99" if how == "off the boards" else "L31", CY))
        hub.cad.store.rev += 1
    if how == "out of service":
        hub.cad.unit_status(uid(hub.cad, "L31"), {"status": "OS", "note": "x", "operator": "x"})
    hub.answer(inc, to="station", who=hub.cy, phone=PC, place=site["id"])
    assert hub.f.picks()[hub.cy]["rig"] == str(uid(hub.cad, "E60"))


def test_an_end_holds_when_the_answer_named_no_rig_and_now_stands_for_another(tmp_path):
    hub = All(tmp_path)
    inc = empty(hub)
    station = hub.f._unit(str(uid(hub.cad, "E60")))["station"]
    site = next(s for s in hub.r._sites() if s["name"] == station)
    other_rig = next(u["name"] for u in hub.r.rigs.ours() if u["station"] == station and u["name"] != "E60")
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET primary_unit = 'E60' WHERE email = ?", (CY,))
        hub.cad.store.rev += 1
    hub.f.consent(hub.cy, PC, True, 2)
    hub.answer(inc, to="station", who=hub.cy, phone=PC, place=site["id"])
    stands(hub, 3000)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": inc["id"]})
    hub.f._rigs_at = (hub.clock.t + 3600, {"E60": {"lat": CALL[0], "lon": CALL[1]}})
    stands(hub, 2900)
    hub.clock.t += rig.FOLLOW_ASK_S
    stands(hub, 2800)
    assert is_behind(hub) and stands(hub, 100)["share"] is False
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OS", "note": "x", "operator": "x"})
    assert hub.f.picks()[hub.cy]["rig"] == str(uid(hub.cad, other_rig))
    assert stands(hub, 2000)["share"] is False and hub.f.my_rig(hub.cy, PC) is None


def test_an_end_on_a_second_call_does_not_undo_the_first(tmp_path):
    hub = All(tmp_path)
    first, second = empty(hub), a_call(hub)
    on_the_way(hub, first, True)
    assert stands(hub, 100)["share"] is False
    hub.clock.t += 60
    on_the_way(hub, second, True)
    assert stands(hub, 100)["share"] is False
    hub.cad.close(second["id"], {"disposition": "COMPLETE", "operator": "x"})
    hub.turn()
    assert [r[0] for r in hub.r._rows("SELECT incident FROM responder_share_over")] == [first["id"]]
    assert stands(hub, 2000)["share"] is False and hub.f.my_rig(hub.cy, PC) is None
