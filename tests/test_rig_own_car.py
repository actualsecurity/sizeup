"""A person tied to a rig, on the way to the firehouse in their own car (docs/mobile-api.md section 6.2), and a chief tied
to their own car who says they took a rig (section 10.3): end to end over /api/v1, with every switch on. Invented people
and places."""
import json

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.cad import rigs as rig
from tests.test_api_v1_rigs import fits
from tests.test_rig_follow import AVA, BEN, CY, DEE, P1, PB, PC, PD, All, empty, other, keyed
from tests.test_rig_location import person, post, status_of, uid
from tests.test_rig_responding import county, key_up

PD2 = "phone-dee-2"
PHONES = {P1: AVA, PB: BEN, PC: CY, PD: DEE, PD2: DEE}
CAR, E60, L31 = "2391", "E60", "L31"
FLAGS = dict.fromkeys(("rigs", "reads", "responders", "rig_choice", "response_location", "chief_cars", "rig_follow",
                       "rig_signs", "driver_lists"), True)


class Everything(All):
    """Every switch on. Ava is a chief tied to 2391; Dee is tied to E60 and drives on her own phone."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.f.signs = True
        post(self.cad, action="tie", id=person(self.cad, DEE), unit=E60)
        self.cad.rigs.choose_phone(DEE, PD)
        ticks = iter(range(1, 100_000))
        self.v1 = V1(switches=Switches(lambda: True, lambda: FLAGS), cad=self.cad,
                     resolver=lambda h: Principal(h["Authorization"], PHONES[h["Authorization"]]),
                     limits=Limits(clock=lambda: float(next(ticks))), log=self.log.append)

    def go(self, phone, method, path, body=None):
        raw = None if body is None else json.dumps(body).encode()
        got, out, _, _ = self.v1.respond(method, path, "", {"Authorization": phone}, read=lambda n: raw)
        assert got == 200, (got, out)
        return json.loads(out)

    def share(self, phone, on=True):
        said = self.go(phone, "PUT", "/api/v1/me/rig/sharing", {"on": on})
        fits("RigSharingResult", said)
        return said

    def say(self, inc, phone, to="station", rig=None, status="responding"):
        self.seq += 1
        self.clock.t += 1
        body = {"status": status, "seq": self.seq, "age_s": 0, **({"to": to} if status != "not_coming" else {}),
                **({"rig": str(uid(self.cad, rig))} if rig else {})}
        if rig and to == "scene" and status == "responding":
            keyed(self, rig)                                # "with the rig" counts with its radio (#1656)
        out = self.go(phone, "PUT", f"/api/v1/me/incidents/{inc['id']}/response", body)
        fits("ResponseResult", out)
        self.turn()
        return out

    def fix(self, phone, north=3000.0, after=40):
        self.clock.t += after
        lat, lon = self.home
        got = self.go(phone, "PUT", "/api/v1/me/rig/position",
                      {"fixes": [{"lat": lat + north / 111_000, "lon": lon, "age_s": 0}]})
        fits("RigFixResult", got)
        self.turn()
        return got

    def in_house(self, phone):
        self.fix(phone, 10, after=120)
        return self.fix(phone, 10)

    def leave(self, phone):
        self.fix(phone, 400)
        return self.fix(phone, 700)

    def snap(self, phone):
        got = self.go(phone, "GET", "/api/v1/snapshot")
        fits("Snapshot", got)
        return got

    def people(self):
        got = self.go(PC, "GET", "/api/v1/rigs")
        fits("RigPlaces", got)
        return got["people"]

    def shown(self):
        return [(p["rig"]["name"], p["state"], p["lat"] is not None) for p in self.people()]

    def place(self, unit):
        got = self.cad.positions().get(unit)
        return None if got is None else round((got["lat"] - self.home[0]) * 111_000)


@pytest.fixture
def hub(tmp_path):
    return Everything(tmp_path)


def dee_going(hub, rig=None, share=True):
    inc = empty(hub)
    if share:
        hub.share(PD)
    out = hub.say(inc, PD, rig=rig)
    return inc, out


# -- a tied person on the way -----------------------------------------------------------------------------------------


def test_only_the_chosen_phone_is_asked(hub):
    assert hub.snap(PD)["rig_sharing"] == "unasked" and "rig_sharing" not in hub.snap(PD2)
    assert hub.share(PD2)["rig_sharing"] is None
    assert hub.share(PD)["rig_sharing"] == "on" and hub.cad.rigs.phone_of(E60) == PD
    assert hub.snap(PD)["my_rig"]["sharing_own_car"] is True
    assert "sharing_own_car" not in (hub.snap(PD2)["my_rig"] or {})


def test_a_chiefs_switch_is_still_their_cars(hub):
    hub.share(P1)
    assert "sharing_own_car" not in hub.snap(P1)["my_rig"]


def test_no_rig_named_is_their_own(hub):
    inc, out = dee_going(hub)
    assert out["my_rig"]["own_car"] == "on_way" and out["my_rig"]["name"] == E60
    hub.fix(PD)
    assert hub.shown() == [(E60, "on_way", True)]
    hub.in_house(PD)
    assert hub.shown() == [(E60, "at_firehouse", False)]
    hub.leave(PD)
    assert hub.shown() == []


def test_shown_on_the_way_then_at_the_firehouse_then_in_the_rig(hub):
    inc, out = dee_going(hub, rig=E60)
    assert out["my_rig"]["own_car"] == "on_way" and out["my_rig"]["share"] and out["my_rig"]["name"] == E60
    mine = hub.snap(PD)["my_rig"]
    assert (mine["share"], mine["own_car"], mine["incident_id"]) == (True, "on_way", str(inc["id"]))
    got = hub.fix(PD)
    assert got["share"] and got["own_car"] == "on_way" and not got["kept"]        # kept is the rig's
    assert hub.shown() == [(E60, "on_way", True)]
    assert hub.place(E60) is None and not hub.cad.store.q("SELECT * FROM assignments")
    assert hub.in_house(PD)["own_car"] == "at_firehouse"
    assert hub.shown() == [(E60, "at_firehouse", False)] and hub.place(E60) is None
    county(hub, inc, E60)
    key_up(hub)
    got = hub.leave(PD)
    assert "own_car" not in got and hub.shown() == []
    assert hub.place(E60) == 700 and status_of(hub.cad, E60) == "RS"


def test_without_the_yes_everything_is_as_before(hub):
    inc, out = dee_going(hub, share=False)
    # the rig's own location takes no yes (6.1's tie): the phone reads for E60 from "to the station"
    assert out["my_rig"]["share"] and "own_car" not in out["my_rig"] and hub.shown() == []
    mine = hub.snap(PD)["my_rig"]
    assert mine["share"] and "own_car" not in mine
    got = hub.fix(PD)
    assert got["share"] and "own_car" not in got and not got["kept"] and hub.shown() == []


@pytest.mark.parametrize("yes", [True, False])
def test_to_station_with_no_rig_named_is_for_the_tied_rig(hub, yes):
    inc = empty(hub)
    if yes:
        hub.share(PD)
    assert not hub.snap(PD)["my_rig"]["share"]
    hub.say(inc, PD)
    assert hub.snap(PD)["my_rig"]["share"] and hub.snap(PD2)["my_rig"]["this_phone"] is False
    hub.in_house(PD)
    county(hub, inc, E60)
    key_up(hub)
    hub.leave(PD)
    assert hub.place(E60) == 700 and status_of(hub.cad, E60) == "RS"


def test_an_automatic_answer_starts_nothing(hub):
    inc = empty(hub)
    hub.seq += 1
    hub.r.set_response(hub.dee, PD, inc["id"], {"status": "responding", "to": "station", "auto": True,
                                                "seq": hub.seq, "age_s": 0}, auto_answers=True)
    assert not hub.snap(PD)["my_rig"]["share"]


def test_an_old_answer_no_longer_counts(hub):
    inc = empty(hub)
    hub.say(inc, PD)
    hub.clock.t += rig.FOLLOW_PICK_S + 1
    assert not hub.snap(PD)["my_rig"]["share"] and hub.f.tied_station(E60) is None


def test_a_rig_out_of_service_starts_nothing(hub):
    inc = empty(hub)
    hub.cad.unit_status(uid(hub.cad, E60), {"status": "OS", "operator": "x"})
    hub.say(inc, PD)
    assert hub.f.tied_station(E60) is None


def test_a_chiefs_answer_with_no_rig_is_not_their_cars(hub):
    inc = empty(hub)
    hub.say(inc, P1)
    assert hub.f.tied_station(CAR) is None


@pytest.mark.parametrize("yes", [True, False])
def test_the_rigs_own_location_never_depends_on_it(hub, yes):
    inc = empty(hub)
    if not yes:
        hub.share(PD, on=False)
    else:
        hub.share(PD)
    county(hub, inc, E60)
    hub.say(inc, PD, rig=E60)
    hub.in_house(PD)
    key_up(hub)
    got = hub.leave(PD)
    assert got["share"] and got["kept"] and hub.place(E60) == 700 and status_of(hub.cad, E60) == "RS"
    assert hub.shown() == []


def test_a_no_takes_them_off_and_leaves_the_rig_sharing(hub):
    inc = empty(hub)
    hub.share(PD)
    county(hub, inc, E60)
    hub.say(inc, PD)
    assert hub.fix(PD)["own_car"] == "on_way" and hub.shown()
    said = hub.share(PD, on=False)
    assert said["rig_sharing"] == "off" and said["my_rig"]["share"] and "own_car" not in said["my_rig"]
    assert hub.shown() == [] and hub.cad.rigs.phone_of(E60) == PD
    assert hub.fix(PD)["share"] and hub.shown() == []


def test_another_rig_picked_is_as_before(hub):
    inc, out = dee_going(hub, rig=L31)
    assert "own_car" not in hub.snap(PD).get("my_rig", {})
    hub.fix(PD)
    assert hub.shown() == [] and hub.place(L31) is None


@pytest.mark.parametrize("end", ["not coming", "to scene", "closed", "45 minutes", "not in the rig", "oos",
                                 "switch off", "another phone"])
def test_it_ends(hub, end):
    inc, _ = dee_going(hub)
    hub.fix(PD)
    assert hub.shown()
    if end == "not coming":
        hub.say(inc, PD, status="not_coming")
    elif end == "to scene":
        hub.say(inc, PD, to="scene")
    elif end == "closed":
        hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
    elif end == "45 minutes":
        for _ in range(9):
            hub.fix(PD, after=295)
        hub.fix(PD, after=60)
    elif end == "not in the rig":
        hub.go(PD, "PUT", "/api/v1/me/rig/phone", {"in_rig": False})
    elif end == "oos":
        hub.cad.unit_status(uid(hub.cad, E60), {"status": "OS", "operator": "x"})
    elif end == "switch off":
        post(hub.cad, action="set", key="on", value=False)
    else:
        hub.cad.rigs.choose_phone(DEE, PD2)
    assert hub.shown() == []
    assert "own_car" not in (hub.snap(PD)["my_rig"] or {})


def test_arrived_shows_them_at_the_firehouse_without_a_place(hub):
    inc, _ = dee_going(hub)
    hub.fix(PD)
    hub.say(inc, PD, status="arrived")
    hub.fix(PD)
    assert hub.shown() == [(E60, "at_firehouse", False)]


def test_in_the_rig_stays_off_the_list_when_the_share_ends(hub):
    inc = empty(hub)
    hub.share(PD)
    county(hub, inc, E60)
    hub.say(inc, PD, rig=E60)
    hub.in_house(PD)
    key_up(hub)
    hub.leave(PD)
    hub.in_house(PD)                                        # back with the rig
    assert hub.shown() == []
    hub.cad.unit_status(uid(hub.cad, E60), {"status": "AQ", "operator": "x"})
    hub.fix(PD, 10)
    assert hub.shown() == []


def test_the_place_is_nowhere_but_the_list(hub):
    inc, _ = dee_going(hub)
    before = hub.cad.store.rev
    for north in (3000, 2000, 1000):
        hub.fix(PD, north)
    assert hub.cad.positions() == {} and hub.cad.store.rev == before
    for doc, in hub.mdb.db.execute("SELECT doc FROM responder_follow_own").fetchall():
        assert set(json.loads(doc)) <= {"since", "at", "gone", "over", "seen", "left", "near"}
    assert str(round(hub.home[0], 2)) not in "\n".join(map(str, hub.log))


# -- a chief who says they took a rig ---------------------------------------------------------------------------------


def chief(hub):
    hub.share(P1)                                            # their yes also chooses the car's phone
    assert hub.cad.rigs.phone_of(CAR) == P1
    inc = empty(hub)
    county(hub, inc)                                         # a tracked call, as the county's are
    return inc


def car_shows_nothing(hub, inc):
    assert hub.place(CAR) is None and hub.on(inc) is None


def rolling(hub, inc):
    """To the station with E60, seen there, the rig keys up and the phone leaves."""
    hub.say(inc, P1, rig=E60)
    hub.fix(P1, 2000)
    assert hub.place(CAR) is None and hub.place(E60) is None and hub.shown() == [(E60, "on_way", True)]
    hub.in_house(P1)
    assert hub.on(inc, E60) and status_of(hub.cad, E60) == "DP"
    key_up(hub)
    return hub.leave(P1)


def test_a_station_and_rig_then_leaves_with_its_radio(hub):
    inc = chief(hub)
    got = rolling(hub, inc)
    assert got["unit_id"] == str(uid(hub.cad, E60)) and got["phase"] == "in_rig"
    assert status_of(hub.cad, E60) == "RS" and hub.place(E60) == 700
    car_shows_nothing(hub, inc)
    hub.fix(P1, 1500)
    assert hub.place(E60) == 1500 and hub.snap(P1)["my_rig"]["name"] == E60
    car_shows_nothing(hub, inc)


def test_b_with_the_rig_tapped_when_already_rolling(hub):
    inc = chief(hub)
    hub.say(inc, P1, rig=E60)
    hub.in_house(P1)
    hub.leave(P1)                                            # nothing on the radio: not yet the rig
    assert hub.place(E60) is None and status_of(hub.cad, E60) == "DP"
    car_shows_nothing(hub, inc)
    hub.say(inc, P1, to="scene", rig=E60)
    got = hub.fix(P1, 1200)
    assert got["unit_id"] == str(uid(hub.cad, E60)) and hub.place(E60) == 1200 and status_of(hub.cad, E60) == "RS"
    car_shows_nothing(hub, inc)


@pytest.mark.parametrize("how", ["returning", "call closed"])
def test_c_returned_while_responding_the_place_goes_on_until_the_rig_is_back(hub, how):
    inc = chief(hub)
    rolling(hub, inc)
    hub.fix(P1, 2500)
    if how == "returning":
        hub.cad.unit_status(uid(hub.cad, E60), {"status": "AV", "operator": "x"})
    else:
        hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
    hub.turn()
    got = hub.fix(P1, 1500)
    assert got["share"] and got["reason"] == "returning" and hub.place(E60) == 1500 and hub.place(CAR) is None
    hub.fix(P1, 10)
    got = hub.fix(P1, 10)
    assert not got["share"] and hub.place(E60) is None and hub.place(CAR) is None


@pytest.mark.parametrize("listed", [(E60, L31), ()])
def test_d_the_rigs_offered_are_their_list_never_their_car(hub, listed):
    inc = chief(hub)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = ? WHERE email = ?", (",".join(listed), AVA))
    choice = hub.go(P1, "GET", f"/api/v1/incidents/{inc['id']}/responders")["rig_choice"]
    ours = {u["name"] for u in hub.r.rigs.ours()}
    assert CAR not in ours and len(ours) > 2
    for key, rest in (("rigs", "others"), ("scene_rigs", "scene_others")):
        assert {u["name"] for u in choice[key]} == set(listed), key
        assert {u["name"] for u in [*choice[key], *choice[rest]]} == ours, rest


def test_d_their_tied_car_is_not_offered_even_on_a_list(hub):
    inc = chief(hub)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = ? WHERE email = ?", (f"{E60},{CAR}", AVA))
    choice = hub.go(P1, "GET", f"/api/v1/incidents/{inc['id']}/responders")["rig_choice"]
    assert {u["name"] for u in choice["rigs"]} == {E60} == {u["name"] for u in choice["scene_rigs"]}


@pytest.mark.parametrize("to", ["station", "scene"])
def test_e_their_car_first_then_a_rig(hub, to):
    inc = chief(hub)
    hub.say(inc, P1, to="scene")
    assert hub.on(inc) and hub.fix(P1, 3000)["kept"] and hub.place(CAR) == 3000
    hub.say(inc, P1, to=to, rig=E60)
    assert hub.on(inc) is None and hub.place(CAR) is None
    if to == "station":
        hub.fix(P1, 1000)
        hub.in_house(P1)
    else:
        hub.fix(P1, 1000)
    assert hub.on(inc, E60) and hub.on(inc) is None and hub.place(CAR) is None


def test_e_a_car_somebody_else_put_on_stays(hub):
    inc = chief(hub)
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, CAR)], "operator": "x"})
    hub.say(inc, P1, to="scene")
    hub.say(inc, P1, rig=E60)
    assert hub.on(inc) and hub.place(CAR) is None                # on the board, shown nowhere


@pytest.mark.parametrize("to", ["station", "scene"])
def test_f_changed_back(hub, to):
    inc = chief(hub)
    hub.say(inc, P1, to=to, rig=E60)
    if to == "station":
        hub.in_house(P1)
    else:
        hub.fix(P1, 1000)
    assert hub.on(inc, E60)
    hub.say(inc, P1, to="scene")
    # (with the rig and its radio it is confirmed, #1656: a changed answer takes nothing off; the place goes either way)
    assert (hub.on(inc, E60) is None) == (to == "station") and hub.on(inc) and hub.place(E60) is None
    got = hub.fix(P1, 2000)
    assert got["unit_id"] == str(uid(hub.cad, CAR)) and got["kept"]
    assert hub.place(CAR) == 2000 and hub.place(E60) is None


# -- the yes is for this tie alone ------------------------------------------------------------------------------------


def rows(hub, table):
    return hub.mdb.db.execute(f"SELECT person, device, sharing FROM {table}").fetchall()


def retie(hub, email, unit, phone):
    if not unit:
        post(hub.cad, action="untie", id=person(hub.cad, email))
        return
    post(hub.cad, action="tie", id=person(hub.cad, email), unit=unit)
    hub.cad.rigs.choose_phone(email, phone)


def test_a_yes_from_before_the_tie_never_shows_them(hub):
    retie(hub, DEE, "", PD)
    assert hub.share(PD)["rig_sharing"] == "on"                             # asked which rig: a driver's yes
    retie(hub, DEE, E60, PD)
    assert hub.snap(PD)["rig_sharing"] == "unasked"
    inc, out = dee_going(hub, share=False)
    hub.fix(PD)
    assert hub.shown() == [] and "own_car" not in hub.snap(PD)["my_rig"]


def test_a_chiefs_yes_is_not_the_yes_of_a_rig_tie(hub):
    post(hub.cad, action="untie", id=person(hub.cad, DEE))
    post(hub.cad, action="untie", id=person(hub.cad, AVA))
    retie(hub, AVA, CAR, P1)
    assert hub.share(P1)["rig_sharing"] == "on"
    retie(hub, AVA, E60, P1)
    assert hub.snap(P1)["rig_sharing"] == "unasked"


def test_a_tie_moved_to_another_rig_is_asked_again(hub):
    hub.share(PD)
    retie(hub, DEE, L31, PD)
    assert hub.snap(PD)["rig_sharing"] == "unasked"
    inc = empty(hub)
    hub.say(inc, PD)
    hub.fix(PD)
    assert hub.shown() == []
    hub.share(PD)
    hub.fix(PD)
    assert hub.shown() == [(L31, "on_way", True)]


def test_a_tied_yes_is_no_rig_pick_yes_once_the_tie_goes(hub):
    hub.share(PD)
    assert rows(hub, "responder_rig_sharing") == []
    retie(hub, DEE, "", PD)
    assert hub.snap(PD)["rig_sharing"] == "unasked"


def test_a_no_is_written_for_both_and_revoking_removes_both(hub):
    hub.share(PD)
    hub.share(PD, on=False)
    assert [r[2] for r in rows(hub, "responder_own_sharing")] == ["off"]
    assert [r[2] for r in rows(hub, "responder_rig_sharing")] == ["off"]
    hub.f.device_revoked(PD)
    assert rows(hub, "responder_own_sharing") == [] == rows(hub, "responder_rig_sharing")
    hub.share(PD)
    hub.f.device_revoked(PD)                                                # also with nothing in the other table
    assert rows(hub, "responder_own_sharing") == []


def test_to_station_again_does_not_undo_not_in_the_rig(hub):
    inc = empty(hub)
    hub.share(PD)
    hub.say(inc, PD)
    hub.fix(PD)
    hub.go(PD, "PUT", "/api/v1/me/rig/phone", {"in_rig": False})
    assert hub.shown() == []
    hub.clock.t += 60
    hub.say(inc, PD)
    hub.fix(PD)
    assert hub.shown() == []


def test_not_coming_to_a_newer_call_does_not_bring_the_older_answer_back(hub):
    inc = empty(hub)
    hub.share(PD)
    hub.say(inc, PD)
    hub.clock.t += 30
    new = other(hub)
    hub.say(new, PD)
    hub.clock.t += 30
    hub.say(new, PD, to=None, status="not_coming")
    hub.fix(PD)
    assert hub.shown() == [] and "own_car" not in hub.snap(PD)["my_rig"]      # (the rig's own sharing is as it was)


@pytest.mark.parametrize("when", ["at_the_firehouse", "just_after_leaving"])
@pytest.mark.parametrize("named", [True, False])
def test_an_answer_to_another_call_does_not_take_the_rig_off_the_one_it_is_on(hub, named, when):
    inc = empty(hub)
    hub.say(inc, PD, rig=E60 if named else None)
    county(hub, inc, E60)
    hub.in_house(PD)
    new = other(hub)
    if when == "at_the_firehouse":
        hub.say(new, PD)
    key_up(hub)
    hub.fix(PD, 400)
    if when == "just_after_leaving":
        hub.say(new, PD)
    hub.fix(PD, 700)
    assert hub.place(E60) == 700 and status_of(hub.cad, E60) == "RS"


def test_an_answer_with_the_rig_named_keeps_no_time_limit(hub):
    inc = empty(hub)
    hub.say(inc, PD, rig=E60)
    hub.clock.t += rig.FOLLOW_PICK_S + 1
    assert hub.f.tied_station(E60) is not None


def test_a_first_no_to_another_call_leaves_them_on_the_list(hub):
    inc = empty(hub)
    hub.share(PD)
    hub.say(inc, PD)
    hub.clock.t += 30
    new = other(hub)
    hub.say(new, PD, to=None, status="not_coming")          # never accepted: already going to the first
    hub.fix(PD)
    assert hub.shown() == [(E60, "on_way", True)] and hub.snap(PD)["my_rig"]["own_car"] == "on_way"


def test_revoking_works_on_a_database_without_the_new_table(hub):
    retie(hub, DEE, "", PD)
    hub.share(PD)
    hub.mdb.db.execute("DROP TABLE responder_own_sharing")
    hub.f.device_revoked(PD)
    assert rows(hub, "responder_rig_sharing") == []


@pytest.mark.parametrize("to", [E60, L31])
def test_the_yes_goes_with_the_tie(hub, to):
    hub.share(PD)
    retie(hub, DEE, "", PD)
    retie(hub, DEE, to, PD)
    assert rows(hub, "responder_own_sharing") == [] and hub.snap(PD)["rig_sharing"] == "unasked"


@pytest.mark.parametrize("status", ["responding", "arrived"])
def test_a_later_to_the_scene_elsewhere_does_not_put_the_rig_where_their_car_is(hub, status):
    inc = empty(hub)
    hub.say(inc, PD)                                        # "to the station", no rig named
    county(hub, inc, E60)
    hub.in_house(PD)
    hub.say(other(hub), PD, to="scene", status=status)      # they go there in their own car
    key_up(hub)                                             # somebody else takes the rig to the first
    hub.leave(PD)
    assert hub.place(E60) is None


def test_not_in_the_rig_from_a_tied_phone_makes_their_answer_crews(hub):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = 'E60' WHERE email = ?", (DEE,))
    inc, _ = dee_going(hub, rig=E60)

    def crew():
        got = hub.go(PD, "GET", f"/api/v1/incidents/{inc['id']}/responders")
        return next(x for x in got["items"] if x["person"]["id"] == hub.dee).get("crew")

    assert crew() is None
    before = hub.r.version()
    hub.go(PD, "PUT", "/api/v1/me/rig/phone", {"in_rig": False})
    assert crew() is True and hub.r.version() > before
    before = hub.r.version()
    hub.go(PD, "PUT", "/api/v1/me/rig/phone", {"in_rig": True})
    assert crew() is None and hub.r.version() > before
