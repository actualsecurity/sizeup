"""In the rig until they aren't (#1401, the `rig_follow` feature). Invented people and places."""
import pytest

from sizeup import responders as R
from tests.test_api_v1_rigs import fits
from tests.test_follow import AVA, BEN, P1, P2, Api, Hub, call
from tests.test_rig_location import CALL, uid

FAR_AWAY = 40_000.0                      # metres north of the firehouse, and of the call


def other(hub, *units):
    inc = hub.cad.create({"type": "STRU", "address": "200 Example Ave", "lat": CALL[0] + 0.004, "lon": CALL[1],
                          "operator": "x"})
    if units:
        hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, u) for u in units], "operator": "x"})
    return inc


class FollowHub(Hub):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.r.scene = self.f.following = True
        self.put = []
        self.f.put_on = lambda *a: self.put.append(a)

    def with_rig(self, inc, unit="E60", who=None, phone=P1, **more):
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
