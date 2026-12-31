"""#1689: answers go with their rig when it is moved to another call, by a person or by a page's split. Invented people
and places."""
from __future__ import annotations

import pytest

from sizeup.cad.store import APP, PERSON
from sizeup.follow import Follow
from sizeup.manning import Manning, _went_on
from tests.test_follow import P1, P2, call
from tests.test_rig_follow import PC, All, FollowHub, other
from tests.test_page_later import answered
from tests.test_rig_location import uid


@pytest.fixture
def hub(tmp_path):
    return FollowHub(tmp_path)


def rig(hub, unit="E60"):
    return str(uid(hub.cad, unit))


def say(hub, inc, who=None, phone=P1, age=0, status="responding", to="station", unit="E60", seq=None, **more):
    hub.clock.t += 5
    hub.seq += 1
    body = {"status": status, "seq": seq or hub.seq, "age_s": age, **more}
    if status == "responding":
        body["to"] = to
        if unit:
            body["rig"] = rig(hub, unit)
    return hub.r.set_response(who or hub.ava, phone, inc["id"], body)


def arrive(hub, inc, to="station", who=None, phone=P1):
    hub.clock.t += 5
    hub.seq += 1
    return hub.r.set_response(who or hub.ava, phone, inc["id"],
                              {"status": "arrived", "to": to, "seq": hub.seq, "age_s": 0})


def got(hub, inc, who=None):
    return hub.listed(inc, who or hub.ava)


def move(hub, inc, unit="E60", by=PERSON, look=True):
    hub.clock.t += 5
    hub.cad.store.assign(inc["id"], [uid(hub.cad, unit)], "JD", by=by)
    if look:
        hub.clock.t += 1
        hub.f.follow_rigs()


def answers(hub):
    return hub.mdb.db.execute("SELECT id, applied, body FROM responder_changes ORDER BY id").fetchall()


def test_a_persons_move_takes_driver_and_crew_along_as_they_were(hub):
    a = call(hub.cad, "E60")
    say(hub, a, hub.ben)
    say(hub, a, hub.ava, P2)                                  # listed first by name, later to pick
    was = {w: got(hub, a, w) for w in (hub.ava, hub.ben)}
    b = other(hub)
    move(hub, b)
    for w in (hub.ava, hub.ben):
        assert got(hub, a, w) is None
        now = got(hub, b, w)
        assert now == was[w] and not {"rig_at", "by_device", "moved", "by_hub"} & set(now)
    assert got(hub, b, hub.ava)["crew"] and "crew" not in got(hub, b, hub.ben)
    assert hub.r.standing(b["id"])[hub.ava]["device"] == P2


@pytest.mark.parametrize("out", [False, True])
def test_arrived_at_the_station_goes_to_the_scene_once_the_rig_is_out(hub, out):
    a = call(hub.cad, "E60")
    say(hub, a)
    arrive(hub, a)
    if out:
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    b = other(hub)
    move(hub, b, look=False)
    if out:
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.f.follow_rigs()
    now = got(hub, b)
    assert got(hub, a) is None
    assert (now["status"], now["to"]) == (("responding", "scene") if out else ("arrived", "station"))


@pytest.mark.parametrize("said", ["arrived", {"status": "not_coming"},
                                  {"status": "responding", "to": "scene", "unit": None}])
def test_what_stays_on_the_old_call(hub, said):
    a = call(hub.cad, "E60")
    say(hub, a)
    arrive(hub, a, "scene") if said == "arrived" else say(hub, a, **said)
    b = other(hub)
    move(hub, b)
    assert got(hub, a) and got(hub, b) is None


def test_an_answer_given_on_the_new_call_wins_and_is_on_one_call_only(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    say(hub, b, status="not_coming")
    move(hub, b)
    assert got(hub, a) is None and got(hub, b)["status"] == "not_coming"


def test_not_in_the_rig_is_not_moved(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    with hub.cad.store.lock:
        hub.mdb.db.execute("INSERT INTO responder_follow_no (person, unit, incident) VALUES (?, ?, ?)",
                           (hub.ava, rig(hub), a["id"]))
        hub.mdb.db.commit()
    b = other(hub)
    move(hub, b)
    assert got(hub, a) and got(hub, b) is None


@pytest.mark.parametrize("by", [APP, "county"])
def test_only_a_persons_move_or_a_split_takes_them(hub, by):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    move(hub, b, by=by)
    assert got(hub, a) and got(hub, b) is None


def test_looking_again_changes_nothing(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    move(hub, b)
    rows, version = answers(hub), hub.r.version()
    hub.f.follow_rigs()
    hub.f.follow_rigs()
    assert answers(hub) == rows and hub.r.version() == version


def test_a_failure_leaves_it_whole_and_the_next_task_moves_it(hub, monkeypatch):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)

    def broken(*args):
        raise OSError("disk")

    with monkeypatch.context() as m:
        m.setattr(hub.r, "_tx", broken)
        move(hub, b)
    assert got(hub, a) and got(hub, b) is None
    after = Follow(hub.r, hub.cad)
    after.following = True
    after.follow_rigs()
    assert got(hub, a) is None and got(hub, b)


@pytest.mark.parametrize("look", [True, False])
def test_two_moves_and_back_again(hub, look):
    a = call(hub.cad, "E60")
    say(hub, a, hub.ben)
    say(hub, a)
    b, c = other(hub), other(hub)
    move(hub, b, look=look)
    move(hub, c)
    for w in (hub.ava, hub.ben):
        assert [bool(got(hub, x, w)) for x in (a, b, c)] == [False, False, True]
    move(hub, a)
    for w in (hub.ava, hub.ben):
        assert [bool(got(hub, x, w)) for x in (a, b, c)] == [True, False, False]
    hub.f.follow_rigs()
    assert got(hub, a, hub.ava)["crew"] and "crew" not in got(hub, a, hub.ben)


def test_a_late_phone_still_goes_along(hub):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    say(hub, a, age=60)                                       # tapped before the move, sent after it
    hub.f.follow_rigs()
    assert got(hub, a) is None and got(hub, b)


def test_a_late_not_coming_follows_the_answer_it_takes_back(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    move(hub, b)
    say(hub, a, age=9, status="not_coming")                   # tapped between the pick and the move
    hub.f.follow_rigs()
    assert got(hub, a) is None and got(hub, b)["status"] == "not_coming"


def test_a_tap_on_the_old_call_after_the_rig_left_goes_along(hub):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    say(hub, a)
    hub.f.follow_rigs()
    assert got(hub, a) is None and got(hub, b)["rig"]["name"] == "E60"


def test_a_tap_on_the_old_call_stays_beside_an_answer_by_hand_on_the_new_one(hub):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    say(hub, b, status="not_coming")
    say(hub, a)
    hub.f.follow_rigs()
    assert got(hub, a)["rig"]["name"] == "E60" and got(hub, b)["status"] == "not_coming"


def test_a_tap_on_the_old_call_stays_once_the_rig_is_back_on_it(hub):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    move(hub, a, by="county")
    say(hub, a)
    hub.f.follow_rigs()
    assert got(hub, a) and got(hub, b) is None


@pytest.mark.parametrize("phone", [P1, P2])
def test_a_late_tap_on_the_new_call_wins_over_a_brought_answer(hub, phone):
    a = call(hub.cad, "E60")
    b = other(hub)
    say(hub, a)
    move(hub, b)
    assert say(hub, b, phone=phone, age=60, status="not_coming")["result"] == "applied"
    hub.f.follow_rigs()
    assert got(hub, a) is None and got(hub, b)["status"] == "not_coming"


def test_on_the_way_to_the_station_through_two_splits_then_not_in_the_rig(hub):
    a = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes()
    hub.pick(a)
    hub.at(2000)
    b, c = other(hub), other(hub)
    move(hub, b)
    move(hub, c)
    mine = hub.mine()
    assert mine["share"] and mine["phase"] == "on_way" and got(hub, c)["status"] == "responding"
    hub.house()
    assert hub.mine()["phase"] == "at_firehouse"
    arrive(hub, c)
    assert got(hub, c)["status"] == "arrived" and got(hub, a) is None and got(hub, b) is None
    hub.f.say(hub.ava, P1, False)
    assert got(hub, c)["rig"]["name"] == "E60" and got(hub, c)["crew"]


def test_a_move_is_forgotten_once_a_call_closes_or_in_time(hub):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    assert hub.cad.store.q("SELECT * FROM rig_moves")
    hub.clock.t += 2 * 3600 + 60
    hub.f.follow_rigs()
    assert not hub.cad.store.q("SELECT * FROM rig_moves")


def test_a_run_moved_to_another_call_has_not_ended():
    def run(at, to):
        return {"assigned_at": at, "cleared_at": to}

    moved = [run(1.0, 5.0), run(5.0, 9.0), run(9.0, None)]
    assert _went_on(moved, moved[0]) is None
    ended = [run(1.0, 5.0), run(6.0, None)]
    assert _went_on(ended, ended[0]) == 5.0


def test_the_first_driver_stays_the_driver_though_listed_after(hub):
    a = call(hub.cad, "E60")
    say(hub, a, hub.ben)
    say(hub, a)
    arrive(hub, a, who=hub.ben)                               # his answer is now the newer one
    b = other(hub)
    move(hub, b)
    assert got(hub, b)["crew"] and "crew" not in got(hub, b, hub.ben)


@pytest.mark.parametrize("to", ["station", "scene"])
def test_with_chiefs_cars_the_rig_stays_where_it_was_put(tmp_path, to):
    hub = All(tmp_path)
    a = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes(hub.cy, PC)
    hub.answer(a, to=to, unit="E60", who=hub.cy, phone=PC)
    hub.turn()
    b = other(hub)
    hub.clock.t += 600
    move(hub, b)
    for _ in range(3):
        hub.clock.t += 10
        hub.turn()
    on = hub.cad.store.q("SELECT a.incident_id FROM assignments a JOIN units u ON u.id = a.unit_id WHERE u.name = "
                         "'E60' AND a.cleared_at IS NULL")
    assert [r["incident_id"] for r in on] == [b["id"]]
    assert answered(hub, a["id"], hub.cy) is None and answered(hub, b["id"], hub.cy)["rig"]["name"] == "E60"


def test_not_in_the_rig_still_counts_for_manning_after_a_move(hub):
    a = call(hub.cad, "E60")
    kept = hub.cad.manning = Manning(hub.r, hub.cad, hub.f, area=False)
    hub.clock.t += 5
    kept.not_in(hub.ava, "E60")
    b = other(hub)
    move(hub, b)
    assert kept._not_in() == {hub.ava: {"E60"}}
    hub.cad.store.set_unit_status(uid(hub.cad, "E60"), hub.cad.store.lists.status_for("free"), "JD", by=PERSON)
    assert kept._not_in() == {}


def test_a_phone_in_the_rig_follows_as_the_hubs_word_and_keeps_its_turn(hub):
    a = call(hub.cad, "E60")
    hub.clock.t += 5
    hub.yes()
    hub.pick(a)
    hub.house()
    hub.ride()
    say(hub, a, hub.ben)                                      # picked after her: crew
    assert hub.mine()["phase"] == "in_rig"
    b = other(hub)
    move(hub, b)
    assert got(hub, a) is None and got(hub, b)["by_hub"] and "crew" not in got(hub, b)
    assert got(hub, b, hub.ben)["crew"] and "by_hub" not in got(hub, b, hub.ben)


@pytest.mark.parametrize("next_tap", ["eta", "arrived"])
def test_the_first_driver_stays_the_driver_at_his_next_tap(hub, next_tap):
    a = call(hub.cad, "E60")
    say(hub, a, hub.ben)
    say(hub, a)
    b = other(hub)
    move(hub, b)
    if next_tap == "eta":
        say(hub, b, hub.ben, eta_s=300)
    else:
        arrive(hub, b, who=hub.ben)
    assert got(hub, b)["crew"] and "crew" not in got(hub, b, hub.ben)


def test_a_newer_answer_replaces_the_one_an_earlier_rig_brought(hub):
    a = call(hub.cad, "E60", "E61")
    b = other(hub)
    say(hub, a)
    move(hub, b)
    say(hub, a, unit="E61")
    move(hub, b, unit="E61")
    assert got(hub, a) is None and got(hub, b)["rig"]["name"] == "E61"


@pytest.mark.parametrize("over", ["closed", "dismissed"])
def test_the_old_call_over_before_the_next_look_loses_nothing(hub, over):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    move(hub, b, look=False)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = ?, closed_at = ? WHERE id = ?", (over, hub.clock.t, a["id"]))
    hub.f.follow_rigs()
    assert got(hub, b)["rig"]["name"] == "E60"


@pytest.mark.parametrize("how", ["dispatch", "attach", "status"])
def test_a_persons_move_on_the_console_takes_them_at_once(hub, how):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    hub.clock.t += 5
    unit = uid(hub.cad, "E60")
    if how == "dispatch":
        hub.cad.dispatch(b["id"], {"unit_ids": [unit], "operator": "x"})
    elif how == "attach":
        hub.cad.attach(b["id"], {"unit_ids": [unit], "operator": "x", "status": "RS"})
    else:
        hub.cad.unit_status(unit, {"status": "RS", "incident_id": b["id"], "operator": "x"})
    assert got(hub, a) is None and got(hub, b)["rig"]["name"] == "E60"


def test_one_persons_failure_holds_up_nobody_else(hub, monkeypatch):
    a = call(hub.cad, "E60")
    say(hub, a)
    say(hub, a, hub.ben)
    b = other(hub)
    real = hub.r.hub_move

    def broken(person, *args):
        if person == min(hub.ava, hub.ben):
            raise OSError("disk")
        return real(person, *args)

    with monkeypatch.context() as m:
        m.setattr(hub.r, "hub_move", broken)
        move(hub, b)
    assert [bool(got(hub, b, w)) for w in sorted((hub.ava, hub.ben))] == [False, True]
    hub.clock.t += 1
    hub.f.follow_rigs()
    assert got(hub, b) and got(hub, b, hub.ben)


def test_arrived_long_ago_is_still_responding_once_moved(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    arrive(hub, a)
    hub.clock.t += 3 * 3600
    b = other(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS", "incident_id": b["id"], "operator": "x"})
    now = got(hub, b)
    assert now is not None and (now["status"], now["to"]) == ("responding", "scene")
    assert now["updated_at"] > hub.clock.t - 60


def test_without_rig_follow_no_move_is_written_down(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    hub.f.following = False
    move(hub, b)
    assert not hub.cad.store.q("SELECT * FROM rig_moves")
    hub.f.following = True
    hub.f.follow_rigs()
    assert got(hub, b) is None


@pytest.mark.parametrize("to", ["station", "scene"])
def test_a_tap_on_the_old_call_once_the_rig_is_released_stays_there(tmp_path, to):
    hub = All(tmp_path)
    a = call(hub.cad, "E60")
    b = other(hub)
    hub.clock.t += 5
    move(hub, b)
    hub.cad.store.set_unit_status(uid(hub.cad, "E60"), hub.cad.store.lists.status_for("free"), "JD", by=PERSON)
    hub.clock.t += 25 * 60
    hub.yes(hub.cy, PC)
    hub.answer(a, to=to, unit="E60", who=hub.cy, phone=PC)
    for _ in range(3):
        hub.clock.t += 10
        hub.turn()                                            # the cars step too
    assert answered(hub, a["id"], hub.cy)["rig"]["name"] == "E60" and answered(hub, b["id"], hub.cy) is None


@pytest.mark.parametrize("wait,carried", [(60, True), (170, True), (25 * 60, False)])
def test_a_tap_on_the_old_call_is_carried_only_from_a_screen_not_yet_updated(hub, wait, carried):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    hub.clock.t += wait - 5
    say(hub, a)
    hub.f.follow_rigs()
    assert [bool(got(hub, x)) for x in (a, b)] == [not carried, carried]


def test_a_tap_on_the_old_call_stays_when_the_rig_is_on_neither(hub):
    a = call(hub.cad, "E60")
    b = other(hub)
    move(hub, b)
    hub.cad.store.set_unit_status(uid(hub.cad, "E60"), hub.cad.store.lists.status_for("free"), "JD", by=PERSON)
    say(hub, a)
    hub.f.follow_rigs()
    assert got(hub, a) and got(hub, b) is None


def test_an_answer_given_before_the_move_is_carried_though_the_rig_was_released_since(hub):
    a = call(hub.cad, "E60")
    say(hub, a)
    b = other(hub)
    move(hub, b, look=False)
    hub.clock.t += 5
    hub.cad.store.set_unit_status(uid(hub.cad, "E60"), hub.cad.store.lists.status_for("free"), "JD", by=PERSON)
    hub.f.follow_rigs()
    assert got(hub, a) is None and got(hub, b)
