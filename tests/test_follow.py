"""Location from the rig choice (#1380, sizeup/follow.py). What must never happen comes first. Invented people and
places."""
import json

import pytest

from sizeup import responders as R
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.responding import ResponderService
from sizeup.api.v1.switches import Switches
from sizeup.cloud.hubstore import MonitorDb
from sizeup.follow import Follow
from tests.test_api_v1_rigs import fits
from tests.test_rig_location import CALL, T0, Clock, add, call, clear_call, make, person, status_of, uid

AVA, BEN, CY = "ava@example.org", "ben@example.org", "cy@example.org"
P1, P2 = "phone-ava", "phone-ben"
DONE = "COMPLETE"


class Hub:
    def __init__(self, tmp_path, tie=False, on=True):
        self.log = []
        self.cad, self.clock = make(tmp_path, clock=Clock(), tie=tie, on=on, log=self.log.append)
        self.cad.profiles = True
        for name, email in (("Ava Sample", AVA), ("Ben Sample", BEN), ("Cy Sample", CY)):
            add(self.cad, name, email)
        with self.cad.store.tx() as db:
            db.execute("UPDATE operators SET rank = 'lt' WHERE email IN (?, ?)", (AVA, BEN))
        self.ava, self.ben, self.cy = (str(person(self.cad, e)) for e in (AVA, BEN, CY))
        self.mdb = MonitorDb(tmp_path / "hub.sqlite")
        self.r = R.Responders(self.mdb, R.CadPeople(self.cad.store, self.cad), R.CadCalls(self.cad.store), None,
                              self.clock, places=lambda: self.cad.firehouses, rigs=R.CadRigs(self.cad))
        self.f = self.cad.follow = self.cad.rigs.choice = Follow(self.r, self.cad)
        self.seq = 0
        home = next(f for f in self.cad.firehouses if f["name"] == "PCFD Headquarters")
        self.home = (home["ll"][1], home["ll"][0])

    def pick(self, inc, unit="E60", who=None, phone=P1, status="responding", **more):
        self.seq += 1
        body = {"status": status, "to": "station", "seq": self.seq, "age_s": 0, **more}
        if status == "responding":
            body["rig"] = str(uid(self.cad, unit))
        return self.r.set_response(who or self.ava, phone, inc["id"], body)

    def yes(self, who=None, phone=P1, on=True):
        self.f.consent(who or self.ava, phone, on)

    def at(self, north=0.0, who=None, phone=P1, after=10, ll=None, **kw):
        """A fix `north` metres from the firehouse (or from ll), `after` seconds later."""
        self.clock.t += after
        lat, lon = ll or self.home
        return self.f.take(who or self.ava, phone, {"lat": lat + north / 111_000, "lon": lon, "at": self.clock.t, **kw})

    def house(self, **kw):
        self.at(5, after=60, **kw)
        return self.at(5, **kw)

    def ride(self, who=None, phone=P1, unit="E60"):
        """The rig goes en route and this phone with it."""
        self.cad.unit_status(uid(self.cad, unit), {"status": "RS"})
        self.at(400, who=who, phone=phone)
        return self.at(700, who=who, phone=phone)

    def mine(self, who=None, phone=P1):
        return self.f.my_rig(who or self.ava, phone)

    def dump(self):
        return "\n".join(self.mdb.db.iterdump()) + "\n".join(self.cad.store.db.iterdump())


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def started(hub, *units):
    """A call, Ava's pick of E60 and her yes."""
    inc = call(hub.cad, *(units or ("E60",)))
    hub.clock.t += 5
    hub.yes()
    hub.pick(inc)
    return inc


FAR = 800.0


def places(hub):
    return (hub.f.positions(), [p for p in hub.f.people() if p["lat"] is not None])


# -- never: a place at the firehouse ----------------------------------------------------------------------------------


def test_no_place_is_served_at_the_firehouse(hub):
    started(hub)
    for north in (0, 60, 140, 5, 0):
        got = hub.at(north)
        assert places(hub) == ({}, [])
    assert got["phase"] == "at_firehouse" and got["share"] and got["kept"]
    [p] = hub.f.people()
    assert (p["state"], p["lat"], p["lon"], p["at"], p["stale"]) == ("at_firehouse", None, None, None, False)


def test_one_fix_near_the_firehouse_is_already_no_place(hub):
    started(hub)
    hub.at(20)
    assert places(hub) == ({}, [])


def test_answered_arrived_is_no_place_either(hub):
    inc = started(hub)
    hub.pick(inc, status="arrived")
    got = hub.at(FAR)
    assert got["phase"] == "at_firehouse" and places(hub) == ({}, [])


# -- never: someone on the way affecting the board --------------------------------------------------------------------


def test_on_the_way_touches_no_unit_recommendation_or_status(hub):
    inc = started(hub)
    board = lambda: (hub.cad.store.units(), hub.cad.recommend(inc["id"], {}), hub.cad.positions(),
                     hub.cad.store.q("SELECT * FROM assignments"), hub.cad.store.rev)
    before = board()
    for north in (900, 700, 500, 300):
        assert hub.at(north)["phase"] == "on_way"
    assert [p["state"] for p in hub.f.people()] == ["on_way"] and hub.f.people()[0]["lat"] is not None
    hub.house()
    assert board() == before and status_of(hub.cad, "E60") != "RS"


# -- never: sharing without a yes -------------------------------------------------------------------------------------


@pytest.mark.parametrize("said", [None, False])
def test_nothing_is_taken_without_a_yes(hub, said):
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    if said is False:
        hub.yes(on=False)
    hub.pick(inc)
    got = hub.at(FAR)
    assert (got["share"], got["kept"]) == (False, False) and hub.mine() is None
    assert places(hub) == ({}, []) and hub.f.people() == []


def test_a_yes_is_that_phones_and_a_no_takes_back_every_phones(hub):
    inc = started(hub)
    assert hub.f.sharing_of(hub.ava, P1) == "on" and hub.f.sharing_of(hub.ava, P2) == "unasked"
    hub.yes(phone=P2)
    hub.at(FAR)
    assert hub.f.people()
    hub.yes(phone=P2, on=False)
    assert hub.f.people() == [] and hub.mine() is None and hub.f.sharing_of(hub.ava, P1) == "off"
    assert hub.at(FAR)["share"] is False


def test_a_tied_person_and_one_not_asked_are_not_offered_it(tmp_path):
    hub = Hub(tmp_path, tie=True)
    tied = str(person(hub.cad, "rig-tablet@example.org"))
    for who in (tied, hub.cy):
        hub.yes(who=who)
        assert hub.f.sharing_of(who, P1) is None
    assert "responder_rig_sharing" not in {r[0] for r in hub.mdb.db.execute("SELECT name FROM sqlite_master")} \
        or not hub.mdb.db.execute("SELECT * FROM responder_rig_sharing").fetchall()


def test_an_automatic_answer_starts_nothing(hub):
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes()
    hub.seq += 1
    hub.r.set_response(hub.ava, P1, inc["id"], {"status": "responding", "to": "station", "seq": hub.seq, "age_s": 0,
                                                "rig": str(uid(hub.cad, "E60")), "auto": True}, True)
    assert hub.mine() is None and hub.at(FAR)["share"] is False


def test_an_answer_from_another_phone_starts_nothing_on_this_one(hub):
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes()
    hub.pick(inc, phone=P2)
    assert hub.mine() is None and hub.at(FAR)["share"] is False


# -- never: a place kept ----------------------------------------------------------------------------------------------


def test_no_place_is_in_a_database_or_the_log(hub):
    started(hub)
    hub.at(FAR)
    hub.house()
    hub.ride()
    assert hub.f.positions()
    text = hub.dump() + "\n".join(hub.log)
    for _, pos in [(k, v) for k, (v, _) in hub.f._here.items()]:
        for n in (pos["lat"], pos["lon"]):
            assert str(n) not in text and f"{n:.4f}" not in text
    assert '"lat"' not in "\n".join(r[0] for r in hub.mdb.db.execute("SELECT doc FROM responder_follow"))


# -- the phases -------------------------------------------------------------------------------------------------------


def test_the_way_in_from_home_to_the_rig(hub):
    inc = started(hub)
    assert hub.mine() == {"unit_id": str(uid(hub.cad, "E60")), "name": "E60", "share": True, "this_phone": True,
                          "reason": "on_call", "by": "choice", "phase": "on_way", "place": hub.mine()["place"],
                          "incident_id": str(inc["id"])}
    assert hub.at(FAR)["phase"] == "on_way" and hub.house()["phase"] == "at_firehouse"
    got = hub.ride()
    assert (got["phase"], got["ask"], got["share"]) == ("in_rig", False, True)
    assert list(hub.f.positions()) == ["E60"] and hub.f.people() == []
    assert hub.cad.positions()["E60"]["source"] == "rig-login"


def test_a_yes_never_seen_at_the_firehouse_is_not_the_rig(hub):
    started(hub)
    hub.at(FAR)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.f.say(hub.ava, P1, True)
    assert hub.at(900)["phase"] == "on_way" and hub.f.positions() == {}


def test_left_before_the_rig_is_asked_and_the_yes_answers(hub):
    started(hub)
    hub.house()
    hub.at(400)
    got = hub.at(700)
    assert (got["phase"], got["ask"]) == ("left", False)             # three minutes for the en route to come
    got = hub.at(700, after=200)
    assert (got["phase"], got["ask"]) == ("left", True) and places(hub) == ({}, []) and hub.f.people() == []
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.f.say(hub.ava, P1, True)
    assert hub.at(900)["phase"] == "in_rig" and list(hub.f.positions()) == ["E60"]


def test_an_unanswered_question_ends_the_share(hub):
    started(hub)
    hub.house()
    hub.at(400)
    hub.at(700)
    hub.at(700, after=200)
    assert hub.at(700, after=901)["share"] is False and hub.mine() is None


def test_not_in_the_rig_wins_until_their_own_yes(hub):
    inc = started(hub)
    hub.house()
    hub.ride()
    hub.f.say(hub.ava, P1, False)
    assert hub.f.positions() == {} and (hub.mine()["share"], hub.mine()["reason"]) == (False, "not_in_rig")
    hub.pick(inc)
    assert hub.at(900)["share"] is False and hub.f.positions() == {}
    hub.f.say(hub.ava, P1, True)
    assert hub.at(900)["phase"] == "in_rig" and list(hub.f.positions()) == ["E60"]


def test_the_rig_in_quarters_and_the_phone_away_asks(hub):
    started(hub)
    hub.house()
    hub.ride()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OL"})
    hub.clock.t += 60
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "AV"})
    hub.clock.t += 600
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.eta.quarters_status})
    got = hub.at(900)
    assert (got["phase"], got["ask"]) == ("left", True) and hub.f.positions() == {}


def test_back_in_quarters_with_the_rig_ends_it(hub):
    started(hub)
    hub.house()
    hub.ride()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OL"})
    hub.clock.t += 60
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "AV"})
    hub.clock.t += 600
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": hub.cad.eta.quarters_status})
    hub.at(5)
    assert hub.at(5)["share"] is False and hub.mine() is None and hub.f.positions() == {}


# (away from the firehouse the same spot twice, so long apart, is a phone that has stopped: #1503)
@pytest.mark.parametrize("minutes,at,gone", [(4, FAR, False), (44, FAR, True), (46, FAR, True), (46, 5, False),
                                             (61, 5, True)])
def test_a_pick_that_never_reaches_the_rig_runs_out(hub, minutes, at, gone):
    started(hub)
    hub.at(at)
    hub.at(at)
    assert (hub.at(at, after=minutes * 60)["share"] is False) is gone


def test_not_coming_and_the_rig_out_of_service_end_it(hub):
    inc = started(hub)
    hub.at(FAR)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OS"})
    assert hub.mine() is None and hub.f.people() == []
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "AV"})
    hub.at(FAR)
    hub.seq += 1
    hub.r.set_response(hub.ava, P1, inc["id"], {"status": "not_coming", "seq": hub.seq, "age_s": 0})
    assert hub.f.people() == [] and hub.mine() is None


def test_a_tied_persons_answer_naming_another_rig_stops_their_tie(tmp_path):
    hub = Hub(tmp_path, tie=True)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rank = 'lt' WHERE email = 'rig-tablet@example.org'")
    inc = call(hub.cad, "E60", "E61")
    assert hub.cad.rigs.sharing("E60").on
    hub.clock.t += 5
    hub.pick(inc, unit="E61", who=str(person(hub.cad, "rig-tablet@example.org")))
    got = hub.cad.rigs.sharing("E60")
    assert (got.on, got.reason) == (False, "getting_other")


def test_two_people_one_rig_the_first_gives_its_place(hub):
    inc = started(hub)
    hub.yes(who=hub.ben, phone=P2)
    hub.pick(inc, who=hub.ben, phone=P2)
    hub.house()
    hub.house(who=hub.ben, phone=P2)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(400)
    hub.at(400, who=hub.ben, phone=P2, after=1)
    hub.at(700)
    got = hub.at(705, who=hub.ben, phone=P2, after=1)
    assert got["reason"] == "standby" and len(hub.f.positions()) == 1
    got = hub.at(1500, who=hub.ben, phone=P2, after=20)
    assert got["ask"] is True


def test_a_revoked_phone_is_gone(hub):
    started(hub)
    hub.at(FAR)
    hub.f.device_revoked(P1)
    assert hub.f.people() == [] and hub.f.sharing_of(hub.ava, P1) == "unasked"


def test_a_standby_writes_nothing(hub):
    started(hub)
    hub.mdb.may_write = lambda: False
    from sizeup.fence import FencedWrite
    with pytest.raises(FencedWrite):
        hub.at(FAR)
    with pytest.raises(FencedWrite):
        hub.yes(on=False)


def test_the_phases_survive_a_handover_and_places_do_not(hub):
    started(hub)
    hub.house()
    hub.ride()
    other = Follow(hub.r, hub.cad)
    assert other.positions() == {} and other.my_rig(hub.ava, P1)["phase"] == "in_rig"


def test_on_scene_far_from_the_call_is_not_the_rig(hub):
    started(hub)
    hub.house()
    hub.ride()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OL"})
    hub.at(1500, after=60)
    got = hub.at(1500)
    assert (got["phase"], got["ask"]) == ("left", True) and hub.f.positions() == {}
    hub.f.say(hub.ava, P1, True)
    hub.at(1500)
    assert hub.at(1500)["phase"] == "in_rig" and list(hub.f.positions()) == ["E60"]


# -- the routes -------------------------------------------------------------------------------------------------------


class Api:
    def __init__(self, tmp_path):
        self.hub = Hub(tmp_path)
        cad = self.hub.cad
        cad.responders = ResponderService(self.hub.r, cad, lambda: self.hub.mdb.may_write(), self.hub.log.append)
        cad.responders.consoled = True
        flags = {"rigs": True, "reads": True, "responders": True, "rig_choice": True, "response_location": True}
        who = {"ava": (P1, AVA), "cy": ("phone-cy", CY)}
        ticks = iter(range(1, 10_000))
        self.v1 = V1(switches=Switches(lambda: True, lambda: flags), cad=cad,
                     resolver=lambda h: Principal(*who[h["Authorization"]]) if "Authorization" in h else None,
                     limits=Limits(clock=lambda: float(next(ticks))), log=self.hub.log.append)

    def call(self, method, path, who="ava", body=None, status=200):
        raw = None if body is None else json.dumps(body).encode()
        got, out, _, _ = self.v1.respond(method, path, "", {"Authorization": who}, read=lambda n: raw)
        out = json.loads(out) if out else None
        assert got == status, (got, out)
        return out


def test_the_app_is_asked_says_yes_answers_and_is_on_the_map(tmp_path):
    api = Api(tmp_path)
    hub = api.hub
    inc = call(hub.cad, "E60")
    hub.clock.t += 5
    assert api.call("GET", "/api/v1/snapshot")["rig_sharing"] == "unasked"
    assert "rig_sharing" not in api.call("GET", "/api/v1/snapshot", "cy")
    said = api.call("PUT", "/api/v1/me/rig/sharing", body={"on": True})
    fits("RigSharingResult", said)
    assert said["rig_sharing"] == "on" and said["my_rig"] is None
    assert api.call("PUT", "/api/v1/me/rig/sharing", "cy", {"on": True})["rig_sharing"] is None
    answer = api.call("PUT", f"/api/v1/me/incidents/{inc['id']}/response",
                      body={"status": "responding", "to": "station", "seq": 1, "age_s": 0,
                            "rig": str(uid(hub.cad, "E60"))})
    fits("ResponseResult", answer)
    assert answer["my_rig"]["phase"] == "on_way"
    hub.clock.t += 10
    got = api.call("PUT", "/api/v1/me/rig/position", body={"fixes": [{"lat": 41.0050, "lon": -73.67, "age_s": 0}]})
    fits("RigFixResult", got)
    assert (got["share"], got["kept"], got["phase"]) == (True, True, "on_way")
    snap = api.call("GET", "/api/v1/snapshot")
    fits("MyRig", snap["my_rig"])
    rigs = api.call("GET", "/api/v1/rigs", "cy")
    fits("RigPlaces", rigs)
    assert [p["state"] for p in rigs["people"]] == ["on_way"]
    assert not [i for i in rigs["items"] if i["live"]]
    tap = api.call("PUT", "/api/v1/me/rig/phone", body={"in_rig": False})
    fits("RigPhoneResult", tap)
    assert tap["my_rig"]["reason"] == "not_in_rig" and api.call("GET", "/api/v1/rigs")["people"] == []
    hub.mdb.may_write = hub.cad.may_write = lambda: False
    api.call("PUT", "/api/v1/me/rig/sharing", body={"on": False}, status=503)
    api.call("PUT", "/api/v1/me/rig/sharing", body={"on": "no"}, status=400)


# -- ends --------------------------------------------------------------------------------------------------------------


def marks(hub):
    return hub.mdb.db.execute("SELECT COUNT(*) FROM responder_follow").fetchone()[0]


def answer(hub, inc, **body):
    hub.seq += 1
    hub.clock.t += 5
    hub.r.set_response(hub.ava, P1, inc["id"], {"seq": hub.seq, "age_s": 0, **body})


@pytest.mark.parametrize("change", [{"status": "not_coming"}, {"status": "responding", "to": "scene"}])
def test_an_answer_taken_back_and_given_again_starts_over(hub, change):
    inc = started(hub)
    hub.house()
    hub.ride()
    answer(hub, inc, **change)
    assert hub.f.positions() == {} and hub.mine() is None
    hub.pick(inc)                                         # nobody looked in between: still not the old mark
    assert hub.mine()["phase"] == "on_way" and hub.at(900)["phase"] == "on_way" and hub.f.positions() == {}


def test_saying_they_arrived_does_not_take_the_rig_away(hub):
    inc = started(hub)
    hub.house()
    hub.ride()
    answer(hub, inc, status="arrived", to="scene")
    assert hub.at(900)["phase"] == "in_rig" and list(hub.f.positions()) == ["E60"]


def test_a_mark_is_dropped_when_the_share_ends(hub):
    started(hub)
    hub.house()
    assert marks(hub) == 1
    hub.f.turn()
    assert marks(hub) == 1
    hub.clock.t += 3601
    was = hub.mdb.may_write
    hub.mdb.may_write = lambda: False
    hub.f.turn()                                          # a standby writes nothing
    assert marks(hub) == 1
    hub.mdb.may_write = was
    hub.f.turn()
    assert '"seen"' not in hub.mdb.db.execute("SELECT doc FROM responder_follow").fetchone()[0]


# -- the review of #1404 -----------------------------------------------------------------------------------------------


def close(hub, inc, unit="E60"):
    clear_call(hub.cad, hub.clock, inc, unit, after=60)
    hub.cad.close(inc["id"], {"disposition": DONE, "operator": "x"})


def test_not_in_the_rig_is_for_that_call_only(hub):
    inc = started(hub)
    hub.house()
    hub.ride()
    hub.f.say(hub.ava, P1, False)
    close(hub, inc)
    again = call(hub.cad, "E60")                          # still on the way back
    hub.clock.t += 5
    hub.pick(again)
    mine = hub.mine()
    assert (mine["share"], mine["incident_id"]) == (True, str(again["id"]))
    assert hub.house()["kept"] is True


def test_an_old_share_ending_late_does_not_swallow_the_next_pick(hub):
    inc = started(hub)
    hub.house()
    hub.ride()
    again = call(hub.cad, "E61")
    hub.clock.t += 5
    hub.pick(again, unit="E60")                           # picked before the old share is seen to end
    hub.clock.t += 5
    hub.f._end((hub.ava, P1))
    assert hub.mine() is not None and hub.mine()["incident_id"] == str(again["id"])


def joined(hub, inc):
    """The call's card joined into another, as a pre-alert's card into the county's (the hub's reading of a page merge,
    stood in for: which card is whose)."""
    other = call(hub.cad, "E61")
    calls = hub.r.calls
    calls._parent = lambda card: other["id"] if card == inc["id"] else None
    calls._children = lambda card: [inc["id"]] if card == other["id"] else []
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'dismissed' WHERE id = ?", (inc["id"],))
        db.execute("UPDATE assignments SET incident_id = ? WHERE incident_id = ?", (other["id"], inc["id"]))
    return other


def test_a_joined_card_keeps_the_mark_of_the_firehouse(hub):
    inc = started(hub)
    hub.house()
    joined(hub, inc)
    assert hub.mine()["phase"] == "at_firehouse"
    assert all(p["lat"] is None for p in hub.f.people())


def test_a_no_survives_the_cards_being_joined(hub):
    inc = started(hub)
    hub.house()
    hub.f.say(hub.ava, P1, False)
    other = joined(hub, inc)
    got = hub.mine()
    assert got["incident_id"] == str(other["id"]) and (got["share"], got["reason"]) == (False, "not_in_rig")
    assert hub.at(FAR, after=60)["share"] is False and places(hub) == ({}, [])


def test_two_phones_at_the_station_end_the_trip_home(hub):
    inc = started(hub)
    hub.yes(who=hub.ben, phone=P2)
    hub.pick(inc, who=hub.ben, phone=P2)
    hub.house()
    hub.house(who=hub.ben, phone=P2)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for north in (400, 700):
        hub.at(north)
        hub.at(north, who=hub.ben, phone=P2, after=2)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OL"})
    hub.clock.t += 60
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "AV"})
    assert hub.cad.rigs.sharing("E60").reason != "in_quarters" and hub.f._unit_share(hub.f._unit(str(uid(hub.cad, "E60")))).on
    for _ in range(3):                                    # turn about, never two of one phone in a row
        hub.at(5, after=60)
        hub.at(5, who=hub.ben, phone=P2, after=5)
    assert not hub.f._unit_share(hub.f._unit(str(uid(hub.cad, "E60")))).on


def test_an_old_clash_is_forgotten_with_the_phones(hub):
    inc = started(hub)
    hub.yes(who=hub.ben, phone=P2)
    hub.pick(inc, who=hub.ben, phone=P2)
    hub.house()
    hub.house(who=hub.ben, phone=P2)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for north in (400, 700):
        hub.at(north)
        hub.at(north, who=hub.ben, phone=P2, after=2)
    hub.at(1500, who=hub.ben, phone=P2, after=20)
    assert hub.f.positions() == {} and hub.mine()["ask"] is True
    hub.clock.t += 600                                    # both stop
    hub.f.turn()
    assert "ask" not in hub.mine() and not hub.f._clash


def dispatched_later(hub):
    """A pick, the firehouse, away in their own car and "I'm in the rig" before the rig is even dispatched."""
    inc = call(hub.cad, "E61")
    hub.clock.t += 5
    hub.yes()
    hub.pick(inc, unit="E60")
    hub.house()
    hub.at(400)
    hub.at(700)
    hub.f.say(hub.ava, P1, True)
    hub.at(3000, after=200)
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    return inc


def test_a_yes_given_away_places_no_rig_from_far_off(hub):
    dispatched_later(hub)
    assert hub.f.positions() == {}                        # nothing before a fix is looked at
    got = hub.at(3000)
    assert (got["phase"], got["ask"]) == ("left", True) and hub.f.positions() == {}
    hub.f.say(hub.ava, P1, True)                          # the rig still isn't out: asked again
    assert hub.at(3000)["ask"] is True and hub.f.positions() == {}
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.f.say(hub.ava, P1, True)
    assert hub.at(3000)["phase"] == "in_rig" and list(hub.f.positions()) == ["E60"]


def test_a_yes_given_away_counts_when_the_phone_is_by_the_station(hub):
    dispatched_later(hub)
    got = hub.at(600, after=300)
    assert got["phase"] == "in_rig" and list(hub.f.positions()) == ["E60"]
