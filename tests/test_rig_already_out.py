"""A crew already out in the rig when a call comes in (#1401, docs/mobile-api.md section 6.2). What must never happen
comes first. Invented people and made-up points."""
import json

import pytest

from sizeup import config, responders as R
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.responding import ResponderService
from sizeup.api.v1.switches import Switches
from sizeup.cad import rigs
from tests.test_api_v1_rigs import fits
from tests.test_follow import AVA, P1, P2, Hub, started
from tests.test_rig_firehouse import house, out, send
from tests.test_rig_location import CALL, PHONE, RIG, TAB, call, make, person, post, uid

FAR200 = {"lat": 42.8000, "lon": -73.6700}             # 200 km north of the call
OUT = {"lat": 41.0300, "lon": -73.6700}                # about 3 km from the call, away from every firehouse


@pytest.fixture(autouse=True)
def no_slack(monkeypatch):
    monkeypatch.setattr(rigs, "EARLY_SLACK_S", 0.0)


@pytest.fixture
def cad(tmp_path):
    c, clock = make(tmp_path)
    c.rigs.already_out = lambda: True
    return c, clock


def on_duty(c, place="here", left=3600.0, ids=None):
    """Their duty, as the hub's wiring would read it."""
    if place == "here":
        f = next(f for f in c.firehouses if f["name"] == "PCFD Headquarters")
        place = {"id": f.get("id") or f["name"], "name": f["name"]}
    c.rigs.duty = lambda p: {"on": True, "until": c.clock() + left, "place": place}


def shown(c):
    return "E60" in c.positions()


def north(of, metres):
    return {"lat": of["lat"] + metres / 111_000, "lon": of["lon"]}


def yes(c):
    c.rigs.say_already_out(RIG, TAB)


# -- never ------------------------------------------------------------------------------------------------------------


def test_a_phone_200_km_away_with_a_yes_never_moves_the_rig(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    assert send(c, clock, FAR200) == "not_at_station"
    assert c.rigs.offer_tied(RIG, TAB) == "too_far"
    yes(c)
    assert send(c, clock, FAR200) == "not_at_station" and not shown(c)


@pytest.mark.parametrize("enroute", [True, False])
def test_standing_still_on_duty_at_the_firehouse_never_moves_it(cad, enroute):
    c, clock = cad
    on_duty(c)
    call(c, "E60")
    if enroute:
        out(c)
    for _ in range(8):
        assert send(c, clock, OUT) == "not_at_station"
    assert not shown(c)


def test_coming_toward_the_firehouse_never_moves_it(cad):
    c, clock = cad
    on_duty(c)
    call(c, "E60")
    out(c)
    start = north(house(c), 2000)
    for i in range(8):
        assert send(c, clock, north(start, -150 * i)) == "not_at_station"
    assert not shown(c)


@pytest.mark.parametrize("kind", ["elsewhere", "ending", "off"])
def test_duty_elsewhere_ending_or_off_moves_nothing(cad, kind):
    c, clock = cad
    if kind == "elsewhere":
        on_duty(c, place={"id": "other", "name": "Another house"})
    elif kind == "ending":
        on_duty(c, left=600.0)
    call(c, "E60")
    out(c)
    for i in range(8):
        assert send(c, clock, north(house(c), 300 + 150 * i)) == "not_at_station"
    assert not shown(c)


def test_use_this_phone_or_in_the_rig_at_home_never_moves_it(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    assert send(c, clock, OUT) == "not_at_station"
    c.rigs.choose_phone(RIG, TAB)
    assert send(c, clock, OUT) == "not_at_station" and not shown(c)


def test_with_the_feature_off_it_is_as_before(tmp_path):
    c, clock = make(tmp_path)
    on_duty(c)
    call(c, "E60")
    out(c)
    for i in range(8):
        assert send(c, clock, north(house(c), 300 + 150 * i)) == "not_at_station"
    assert c.rigs.offer_tied(RIG, TAB) is None and c.rigs._unseen == {}
    yes(c)
    assert not shown(c)


def test_not_in_the_rig_wins_and_the_place_held_goes(cad):
    c, clock = cad
    call(c, "E60")
    send(c, clock, OUT)
    assert c.rigs._unseen
    c.rigs.not_in_rig(RIG, TAB)
    assert not c.rigs._unseen and c.rigs.offer_tied(RIG, TAB) is None
    yes(c)
    assert not shown(c)


@pytest.mark.parametrize("how", ["signed_out", "switch", "removed", "share_over"])
def test_the_place_held_is_dropped(cad, how):
    c, clock = cad
    call(c, "E60")
    send(c, clock, OUT)
    assert c.rigs._unseen
    if how == "signed_out":
        c.rigs.free_phone(RIG, TAB)
    elif how == "switch":
        post(c, action="set", key="on", value=False)
    elif how == "removed":
        c.rigs.remove_phone(RIG)
    else:
        c.unit_status(uid(c, "E60"), {"status": "AQ"})
        send(c, clock, OUT)
    assert not c.rigs._unseen


def test_the_place_held_is_served_to_no_one_and_kept_nowhere(tmp_path):
    lines = []
    c, clock = make(tmp_path, log=lines.append)
    c.rigs.already_out = lambda: True
    call(c, "E60")
    send(c, clock, OUT)
    assert not shown(c) and c.rigs.positions() == {}
    text = "\n".join(c.store.db.iterdump()) + "\n".join(lines)
    assert str(OUT["lat"]) not in text


def test_an_old_place_is_no_ground_for_a_yes(cad):
    c, clock = cad
    call(c, "E60")
    send(c, clock, OUT)
    clock.t += 90
    assert c.rigs.offer_tied(RIG, TAB) is None
    yes(c)
    assert not shown(c)


# -- the yes ----------------------------------------------------------------------------------------------------------


def test_a_yes_from_near_gives_the_rigs_place_at_once_and_goes_on(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    send(c, clock, OUT)
    assert c.rigs.offer_tied(RIG, TAB) == "open"
    yes(c)
    assert shown(c) and c.rigs.offer_tied(RIG, TAB) is None
    assert send(c, clock, north(OUT, 200)) is True and shown(c)


def test_asked_when_on_duty_elsewhere_then_offered_quietly(cad):
    c, clock = cad
    on_duty(c, place=None)
    call(c, "E60")
    out(c)
    send(c, clock, OUT)
    assert c.rigs.offer_tied(RIG, TAB) == "ask"
    for _ in range(16):
        send(c, clock, OUT, step=60)
    assert c.rigs.offer_tied(RIG, TAB) == "open"


@pytest.mark.parametrize("code", ["OA", "ET"])
def test_asked_when_the_unit_was_already_out(cad, code):
    c, clock = cad
    c.unit_status(uid(c, "E60"), {"status": code})
    clock.t += 60
    call(c, "E60")
    send(c, clock, OUT)
    assert c.rigs.offer_tied(RIG, TAB) == "ask"


def test_moving_off_on_duty_as_the_rig_goes_out_counts_by_itself(cad):
    c, clock = cad
    on_duty(c)
    call(c, "E60")
    out(c)
    got = [send(c, clock, north(house(c), 300 + 150 * i)) for i in range(3)]
    assert got[0] == "not_at_station" and got[-1] is True and shown(c)


def test_late_after_the_rig_went_it_does_not(cad):
    c, clock = cad
    on_duty(c)
    call(c, "E60")
    out(c)
    clock.t += 300
    for i in range(6):
        assert send(c, clock, north(house(c), 300 + 150 * i)) == "not_at_station"


def test_asked_from_many_threads_at_once(cad):
    import threading
    c, clock = cad
    on_duty(c, place=None)
    call(c, "E60")
    send(c, clock, OUT)
    wrong = []

    def look(i):
        try:
            for n in range(150):
                c.rigs.offer_tied(RIG, TAB)
                if i == 0 and n % 5 == 0:
                    c.rigs._forget_out(lambda who: True)
        except Exception as e:  # noqa: BLE001
            wrong.append(e)

    threads = [threading.Thread(target=look, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wrong == []


# -- a rig picked in an answer ----------------------------------------------------------------------------------------


@pytest.fixture
def hub(tmp_path):
    h = Hub(tmp_path)
    h.cad.rigs.already_out = lambda: True
    h.cad.rigs.duty = h.r.duty_of
    return h


def rel(hub, metres):
    return (hub.home[0] + metres / 111_000, hub.home[1])


def test_a_picks_yes_from_far_never_moves_the_rig(hub):
    started(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(ll=(FAR200["lat"], FAR200["lon"]))
    assert hub.f.offer(hub.ava, P1) == "too_far"
    hub.f.say_already_out(hub.ava, P1)
    assert hub.f.positions() == {} and hub.mine()["phase"] == "on_way"


def test_a_picks_plain_in_the_rig_still_needs_the_firehouse(hub):
    started(hub)
    hub.at(ll=rel(hub, 3000))
    hub.f.say(hub.ava, P1, True)
    assert hub.f.positions() == {} and hub.mine()["phase"] == "on_way"


def test_a_picks_yes_puts_the_rig_where_the_phone_is(hub):
    started(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    got = hub.at(ll=rel(hub, 3000))
    assert got["in_rig_offer"] == "open" and hub.mine()["in_rig_offer"] == "open"
    hub.f.say_already_out(hub.ava, P1)
    assert hub.mine()["phase"] == "in_rig" and "in_rig_offer" not in hub.mine()
    assert "E60" in hub.f.positions()
    hub.at(ll=rel(hub, 3100))
    assert "E60" in hub.f.positions()
    hub.f.say(hub.ava, P1, False)
    assert hub.f.positions() == {}


def test_a_yes_far_from_the_station_is_not_held_to_a_kilometre(hub):
    started(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(ll=rel(hub, 6000))
    hub.f.say_already_out(hub.ava, P1)
    hub.at(ll=rel(hub, 6100))
    assert hub.mine()["phase"] == "in_rig" and "E60" in hub.f.positions()


def test_a_pick_on_duty_at_the_firehouse_moving_off_counts(hub):
    started(hub)
    f = next(f for f in hub.cad.firehouses if f["name"] == "PCFD Headquarters")
    hub.r.set_duty(hub.ava, P1, {"on": True, "place": f.get("id") or f["name"], "seq": 900, "age_s": 0})
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for metres in (300, 500, 700):
        hub.at(ll=rel(hub, metres))
    assert hub.mine()["phase"] == "in_rig" and "E60" in hub.f.positions()


# -- the routes and the flag ------------------------------------------------------------------------------------------


class Api:
    def __init__(self, tmp_path, on):
        self.hub = Hub(tmp_path, tie=True)
        cad = self.hub.cad
        cad.responders = ResponderService(self.hub.r, cad, lambda: self.hub.mdb.may_write(), self.hub.log.append)
        cad.rigs.already_out = lambda: on
        flags = {"rigs": True, "reads": True, "responders": True, "rig_choice": True, "response_location": True}
        ticks = iter(range(1, 10_000))
        self.v1 = V1(switches=Switches(lambda: True, lambda: flags), cad=cad,
                     resolver=lambda h: Principal(P1, RIG), limits=Limits(clock=lambda: float(next(ticks))),
                     log=self.hub.log.append)
        cad.rigs.choose_phone(RIG, P1)

    def call(self, method, path, body=None, status=200):
        raw = None if body is None else json.dumps(body).encode()
        got, out_, _, _ = self.v1.respond(method, path, "", {"Authorization": "x"}, read=lambda n: raw)
        out_ = json.loads(out_) if out_ else None
        assert got == status, (got, out_)
        return out_


def test_the_app_is_offered_it_and_says_yes(tmp_path):
    api = Api(tmp_path, True)
    hub = api.hub
    call(hub.cad, "E60")
    out(hub.cad)
    hub.clock.t += 10
    got = api.call("PUT", "/api/v1/me/rig/position", {"fixes": [{**OUT, "age_s": 0}]})
    fits("RigFixResult", got)
    assert got["in_rig_offer"] == "open" and got["kept"] is False
    mine = api.call("GET", "/api/v1/snapshot")["my_rig"]
    fits("MyRig", mine)
    assert mine["in_rig_offer"] == "open"
    for bad in ({"in_rig": False, "already_out": True}, {"in_rig": True, "already_out": "yes"}):
        api.call("PUT", "/api/v1/me/rig/phone", bad, status=400)
    said = api.call("PUT", "/api/v1/me/rig/phone", {"in_rig": True, "already_out": True})
    fits("RigPhoneResult", said)
    assert "in_rig_offer" not in said["my_rig"] and "E60" in hub.cad.positions()


def test_without_the_feature_the_field_is_refused_and_nothing_is_offered(tmp_path):
    api = Api(tmp_path, False)
    call(api.hub.cad, "E60")
    api.hub.clock.t += 10
    got = api.call("PUT", "/api/v1/me/rig/position", {"fixes": [{**OUT, "age_s": 0}]})
    assert "in_rig_offer" not in got and "in_rig_offer" not in api.call("GET", "/api/v1/snapshot")["my_rig"]
    api.call("PUT", "/api/v1/me/rig/phone", {"in_rig": True, "already_out": True}, status=400)


def test_the_flag_is_off_unless_named_and_needs_rigs(tmp_path):
    for features, ok in (('["auth", "rig_already_out"]', False), ('["auth", "rigs", "rig_already_out"]', True),
                         ('["auth", "rigs"]', True)):
        f = tmp_path / "config.toml"
        f.write_text(f'[cloud]\nrole = "hub"\n\n[mobile]\nenabled = true\nfeatures = {features}\n')
        if ok:
            assert ("rig_already_out" in config.load(f).mobile_features) == ("already" in features)
        else:
            with pytest.raises(config.ConfigError, match='needs "rigs"'):
                config.load(f)


# -- review of #1401 --------------------------------------------------------------------------------------------------


def automatic(hub, left):
    """Their automatic duty at headquarters, as the hub holds it; `left`: when the phone left it, or None."""
    f = next(f for f in hub.cad.firehouses if f["name"] == "PCFD Headquarters")
    now = hub.clock()
    record = {"since": now - 3600, "until": now + 3600, "changed": now, "left": left,
              "place": {"id": f.get("id") or f["name"], "name": f["name"]}}
    hub.r._auto_of = lambda person: record


@pytest.mark.parametrize("left, counts", [(None, True), (1.0, False)])
def test_automatic_duty_they_have_left_is_not_at_the_firehouse(hub, left, counts):
    started(hub)
    automatic(hub, left)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for metres in (300, 500, 700):
        hub.at(ll=rel(hub, metres))
    assert (hub.mine()["phase"] == "in_rig") is counts and bool(hub.f.positions()) is counts


def test_on_duty_from_kilometres_away_moving_off_counts_nothing(cad):
    c, clock = cad
    on_duty(c)
    call(c, "E60")
    out(c)
    for i in range(8):                                  # 4 km out and going farther
        assert send(c, clock, north(house(c), 4000 + 150 * i)) == "not_at_station"
    assert not shown(c)


def test_no_offer_and_no_yes_before_the_unit_is_on_the_call_or_out(hub):
    inc = started(hub, "E61")                           # picked E60, which is not on it
    hub.at(ll=rel(hub, 9000))
    assert hub.f.offer(hub.ava, P1) is None and "in_rig_offer" not in hub.mine()
    hub.f.say_already_out(hub.ava, P1)
    hub.cad.dispatch(inc["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(ll=rel(hub, 9000))
    assert hub.f.positions() == {} and hub.mine()["phase"] == "on_way"
    assert hub.f.offer(hub.ava, P1) == "open"           # on it now


def test_offered_before_dispatch_when_the_unit_is_already_out(hub):
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OA"})
    hub.clock.t += 60
    started(hub, "E61")
    hub.at(ll=rel(hub, 3000))
    assert hub.f.offer(hub.ava, P1) == "ask"


def statements(hub, fn):
    seen = []
    dbs = (hub.cad.store.db, hub.mdb.db)
    for db in dbs:
        db.set_trace_callback(seen.append)
    try:
        fn()
    finally:
        for db in dbs:
            db.set_trace_callback(None)
    return len(seen)


def test_an_offer_costs_the_same_whoever_else_is_sharing(hub):
    inc = started(hub)
    hub.at(ll=rel(hub, 3000))
    look = lambda: hub.f.offer(hub.ava, P1)
    look()                                              # (what is cached until something changes: read)
    alone = statements(hub, look)
    hub.yes(who=hub.ben, phone=P2)
    hub.pick(inc, unit="L31", who=hub.ben, phone=P2)
    hub.at(ll=rel(hub, 3000), who=hub.ben, phone=P2)
    for n in range(30):                                 # thirty more phones with a place held
        hub.f._here[(f"{1000 + n}", f"phone-{n}")] = hub.f._here[(hub.ben, P2)]
    look()
    assert statements(hub, look) <= alone + 2           # (the clock may cross a minute)


def test_another_phone_already_in_that_rig_elsewhere_stops_the_offer(hub):
    inc = started(hub)
    hub.yes(who=hub.ben, phone=P2)
    hub.pick(inc, who=hub.ben, phone=P2)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(ll=rel(hub, 3000), who=hub.ben, phone=P2)
    hub.f.say_already_out(hub.ben, P2)
    assert "E60" in hub.f.positions()
    hub.at(ll=rel(hub, 5000))
    assert hub.f.offer(hub.ava, P1) is None
    hub.at(ll=rel(hub, 3050), after=100)                  # (as far as a car could have come)
    hub.at(ll=rel(hub, 3050), who=hub.ben, phone=P2, after=1)
    assert hub.f.offer(hub.ava, P1) == "open"


@pytest.mark.parametrize("how", ["aged", "share_over"])
def test_a_place_no_longer_of_use_goes_without_another_fix(cad, how):
    c, clock = cad
    call(c, "E60")
    send(c, clock, OUT)
    assert c.rigs._unseen
    if how == "aged":
        clock.t += 90
        c.rigs.positions()
    else:
        c.unit_status(uid(c, "E60"), {"status": "AQ"})
        assert c.rigs.offer_tied(RIG, TAB) is None
    assert not c.rigs._unseen


def test_a_move_between_two_cards_of_one_call_is_not_already_out(cad):
    c, clock = cad
    first = call(c, "E60")
    out(c)
    clock.t += 60
    second = call(c, "E60")
    c.rigs.family = lambda iid: {first["id"], second["id"]}
    send(c, clock, OUT)
    assert c.rigs.offer_tied(RIG, TAB) == "open"


# -- dispatched only: still in the bay ---------------------------------------------------------------------------------


def test_a_tied_rig_only_dispatched_is_offered_to_nobody(cad):
    c, clock = cad
    call(c, "E60")
    send(c, clock, OUT)
    assert c.rigs.offer_tied(RIG, TAB) is None
    send(c, clock, FAR200)
    assert c.rigs.offer_tied(RIG, TAB) is None          # nor why not
    send(c, clock, OUT)
    yes(c)
    assert not shown(c)
    c.unit_status(uid(c, "E60"), {"status": "RS"})
    send(c, clock, OUT)
    assert c.rigs.offer_tied(RIG, TAB) == "open"


def test_a_picked_rig_only_dispatched_is_offered_to_nobody(hub):
    started(hub)
    hub.at(ll=rel(hub, 9000))
    assert hub.f.offer(hub.ava, P1) is None and "in_rig_offer" not in hub.mine()
    hub.f.say_already_out(hub.ava, P1)
    assert hub.f.positions() == {} and hub.mine()["phase"] == "on_way"
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.at(ll=rel(hub, 9000))
    assert hub.f.offer(hub.ava, P1) == "open" and hub.f.positions() == {}


def test_on_another_call_it_never_left_for_it_is_not_already_out(hub):
    other = hub.cad.create({"type": "STRU", "address": "200 Example Ave", "lat": 41.02, "lon": -73.70, "operator": "x"})
    hub.cad.dispatch(other["id"], {"unit_ids": [uid(hub.cad, "E60")], "operator": "x"})    # still in the bay
    hub.clock.t += 60
    started(hub, "E61")                                 # picked E60, which is not on this one
    hub.at(ll=rel(hub, 9000))
    assert hub.f.offer(hub.ava, P1) is None
