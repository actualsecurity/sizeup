"""A chief's answer puts their car, or the rig they picked, on the call (#1422, docs/mobile-api.md section 10.3,
sizeup/chiefcars.py). What must never happen is tested beside what must. Invented people and places."""
import json
import threading
from types import SimpleNamespace

import pytest

from sizeup import responders as R
from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.responding import ResponderService
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from sizeup.chiefcars import ChiefCars
from sizeup.cad.store import app_only
from sizeup.cloud.hubstore import MonitorDb
from sizeup.config import ConfigError, load
from sizeup.fence import FencedWrite
from sizeup.follow import Follow
from tests.test_api_v1_rigs import fits
from tests.test_early_accept import accept_first, county
from tests.test_full_department import R as County
from tests.test_rig_location import CALL, Clock, add, call, make, person, post, status_of, uid

AVA, BEN = "ava@example.org", "ben@example.org"
P1, P2, PB = "phone-ava", "phone-ava-2", "phone-ben"
CAR, CAR2, RIG, RIG_B = "2391", "2392", "E60", "L31"


class Hub:
    def __init__(self, tmp_path, cad=None, clock=None):
        self.log = []
        if cad is None:
            cad, clock = make(tmp_path, clock=Clock(), tie=False, log=self.log.append)
        else:
            cad.log = self.log.append
            for c in (RIG, RIG_B):
                cad.unit_station(uid(cad, c), {"station": "PCFD Headquarters"})
            post(cad, action="set", key="on", value=True)
        self.cad, self.clock = cad, clock
        cad.profiles = True
        for name, email, car in (("Ava Sample", AVA, CAR), ("Ben Sample", BEN, CAR2)):
            add(cad, name, email)
            post(cad, action="tie", id=person(cad, email), unit=car)
        with cad.store.tx() as db:
            db.execute("UPDATE operators SET rank = 'lt' WHERE email IN (?, ?)", (AVA, BEN))
        self.ava, self.ben = str(person(cad, AVA)), str(person(cad, BEN))
        self.mdb = MonitorDb(tmp_path / "hub.sqlite")
        self.r = R.Responders(self.mdb, R.CadPeople(cad.store, cad), R.CadCalls(cad.store), None, self.clock,
                              places=lambda: cad.firehouses, rigs=R.CadRigs(cad))
        self.service = cad.responders = ResponderService(self.r, cad, lambda: self.mdb.may_write(), self.log.append)
        self.f = cad.follow = cad.rigs.choice = Follow(self.r, cad)
        self.cars = self.service.cars = self.f.cars = cad.rigs.car = ChiefCars(self.r, cad, self.f, self.log.append)
        self.seq = 0
        home = next(f for f in cad.firehouses if f["name"] == "PCFD Headquarters")
        self.home = (home["ll"][1], home["ll"][0])

    def turn(self):
        self.service.turn()
        assert not [x for x in self.log if x.startswith(("responders:", "chief cars:"))], self.log

    def yes(self, who=None, phone=P1, on=True):
        self.f.consent(who or self.ava, phone, on)

    def answer(self, inc, to="scene", unit=None, who=None, phone=P1, status="responding", age=0, turn=True, **more):
        self.seq += 1
        self.clock.t += 1
        body = {"status": status, "seq": self.seq, "age_s": age, **more}
        if status == "responding":
            body["to"] = to
        if unit:
            body["rig"] = str(uid(self.cad, unit))
        out = self.r.set_response(who or self.ava, phone, inc["id"], body, True)
        if turn:
            self.turn()
        return out

    def mine(self, inc, who=None):
        return self.cars.my_unit(who or self.ava, inc["id"])

    def on(self, inc, unit=CAR) -> dict | None:
        return self.cad.store.one("SELECT * FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NULL",
                                  (inc["id"], uid(self.cad, unit)))

    def only(self, aid) -> bool:
        return bool(self.cad.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.id = ? AND {app_only('a')}", (aid,)))

    def mark(self, aid) -> dict | None:
        return self.cad.store.one("SELECT * FROM app_units WHERE assignment_id = ?", (aid,))

    def rows(self, unit=CAR):
        return self.cad.store.q("SELECT * FROM assignments WHERE unit_id = ? ORDER BY id", (uid(self.cad, unit),))

    def lines(self, inc):
        return [e["text"] for e in self.cad.full(inc["id"])["events"]]

    def at(self, north=0.0, phone=P1, after=10):
        self.clock.t += after
        lat, lon = self.home
        return self.f.take(self.ava, phone, {"lat": lat + north / 111_000, "lon": lon, "at": self.clock.t})

    def house(self):
        self.at(5, after=60)
        self.at(5)
        self.turn()

    def leave(self):
        self.at(400)
        self.at(700)
        self.turn()


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def a_call(hub, *units):
    if units:
        return call(hub.cad, *units)
    return hub.cad.create({"type": "STRU", "address": "100 Example Ave", "lat": CALL[0], "lon": CALL[1], "operator": "x"})


def going(hub, **kw):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, **kw)
    return inc


def clean(hub, inc):
    """Nothing the app did: no unit, no line naming it."""
    return not hub.cad.store.q("SELECT * FROM app_units") and hub.on(inc) is None \
        and not [t for t in hub.lines(inc) if "app" in t.lower().split()]


def times(a):
    return (a["dispatched_at"], a["enroute_at"], a["onscene_at"])


# -- to the scene --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["pcfd", "60control"])
def test_to_the_scene_puts_their_car_on_as_responding(hub, mode):
    hub.cad.auto.set_mode(mode, "x")
    inc = going(hub)
    a = hub.on(inc)
    assert status_of(hub.cad, CAR) == "RS" and times(a) == (None, None, None)
    assert hub.only(a["id"]) and hub.mark(a["id"])["person"] == hub.ava and hub.mark(a["id"])["seq"] == 1
    [line] = [t for t in hub.lines(inc) if t.startswith(CAR)]
    assert "app answer" in line and "Ava Sample" in line
    assert hub.cad.full(inc["id"])["status"] == "active"
    assert not hub.cad.store.q("SELECT * FROM manual_edits WHERE incident_id = ? AND field LIKE 'unit:%'", (inc["id"],))
    assert not hub.cad.store.q("SELECT * FROM dispatches WHERE incident_id = ?", (inc["id"],))
    assert not hub.cad.store.q("SELECT * FROM hand_rigs")
    assert hub.mine(inc) == {"id": str(uid(hub.cad, CAR)), "name": CAR, "state": "on"}


def test_the_answer_is_saved_first_and_a_failing_write_never_costs_it(hub, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("no")
    monkeypatch.setattr(hub.cad.store, "assign", boom)
    inc = a_call(hub)
    hub.yes()
    out = hub.answer(inc, turn=False)
    assert out["result"] == "applied" and hub.on(inc) is None and hub.mine(inc)["state"] == "waiting"
    hub.service.turn()
    assert hub.mine(inc) == {"id": str(uid(hub.cad, CAR)), "name": CAR, "state": "not_put", "why": "failed"}
    assert hub.r.responders(inc["id"], hub.ava, P1)["mine"]["to"] == "scene"
    monkeypatch.undo()
    hub.service.turn()
    assert hub.on(inc) is None                                  # not tried again


def test_without_location_nothing_is_written(hub):
    inc = a_call(hub)
    before = (hub.lines(inc), hub.cad.store.rev)
    hub.answer(inc)
    assert (hub.lines(inc), hub.cad.store.rev) == before and hub.on(inc) is None
    assert hub.mine(inc)["why"] == "no_location"


def test_the_settings_switch_off_is_no_location(hub):
    inc = a_call(hub)
    hub.yes()
    post(hub.cad, action="set", key="on", value=False)
    hub.answer(inc)
    assert hub.on(inc) is None and hub.mine(inc)["why"] == "no_location"


def test_a_yes_within_two_minutes_of_the_tap_puts_it_on_and_later_does_not(hub):
    inc = a_call(hub)
    hub.answer(inc)
    hub.clock.t += 100
    hub.yes()
    hub.turn()
    assert hub.on(inc) and hub.mine(inc)["state"] == "on"
    late = a_call(hub)
    hub.yes(on=False)
    hub.answer(late, who=hub.ben, phone=PB)
    hub.clock.t += 130
    hub.yes(who=hub.ben, phone=PB)
    hub.turn()
    assert hub.on(late, CAR2) is None and hub.mine(late, hub.ben)["why"] == "no_location"


@pytest.mark.parametrize("age,put", [(0, True), (119, True), (121, False), (3600, False)])
def test_only_a_fresh_answer(hub, age, put):
    inc = going(hub, age=age)
    assert bool(hub.on(inc)) is put
    if not put:
        assert clean(hub, inc) and hub.mine(inc)["why"] == "too_late"


def test_an_answer_first_looked_at_long_after_puts_no_car_on(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    hub.clock.t += 500                       # a handover, or the feature switched on
    hub.turn()
    assert clean(hub, inc) and hub.mine(inc)["why"] == "too_late"


def test_an_automatic_answer_puts_nothing_on(hub):
    inc = going(hub, auto=True)
    assert clean(hub, inc) and hub.mine(inc) is None


def test_a_closed_and_a_queued_call_get_nothing(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
    hub.turn()
    assert hub.on(inc) is None and hub.mine(inc)["why"] == "call_over"
    queued = hub.cad.store.create_incident(type="STRU", address="101 Example Ave", status="queued")
    hub.answer({"id": queued})
    # it takes no unit, but nobody is told that a call still waiting to be accepted is over
    assert not hub.rows(CAR) and hub.mine({"id": queued})["state"] == "not_put"
    assert "why" not in hub.mine({"id": queued})
    for status, why in (("active", None), ("closed", "call_over"), ("dismissed", "call_over")):
        with hub.cad.store.tx() as db:
            db.execute("UPDATE incidents SET status = ? WHERE id = ?", (status, queued))
        hub.turn()
        assert not hub.rows(CAR) and hub.mine({"id": queued}).get("why") == why


def test_not_tied_any_more_or_an_untied_person_changes_nothing(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    post(hub.cad, action="untie", id=int(hub.ava))
    hub.turn()
    assert clean(hub, inc) and hub.mine(inc) is None
    assert hub.r.responders(inc["id"], hub.ava, P1)["mine"]["to"] == "scene"


def test_out_of_service_is_refused_with_a_line(hub):
    hub.cad.unit_status(uid(hub.cad, CAR), {"status": "OS", "note": "broken", "operator": "x"})
    inc = going(hub)
    assert hub.on(inc) is None and status_of(hub.cad, CAR) == "OS" and hub.mine(inc)["why"] == "out_of_service"
    assert any("not put on this call" in t for t in hub.lines(inc))


def test_busy_on_another_call_is_not_moved_and_said_once(hub):
    other = a_call(hub, CAR)
    inc = going(hub)
    hub.turn()
    hub.turn()
    assert hub.on(other) and hub.on(inc) is None and hub.mine(inc)["why"] == "busy"
    assert len([t for t in hub.lines(inc) if "still on" in t]) == 1


@pytest.mark.parametrize("was,then", [("DP", "RS"), ("RS", "RS"), ("OL", "OL")])
def test_a_car_already_on_goes_forward_only_and_gets_no_mark(hub, was, then):
    inc = a_call(hub, CAR)
    if was != "DP":
        hub.cad.unit_status(uid(hub.cad, CAR), {"status": was, "operator": "x"})
    stamped = times(hub.on(inc))
    hub.yes()
    hub.answer(inc)
    assert status_of(hub.cad, CAR) == then and times(hub.on(inc)) == stamped and len(hub.rows()) == 1
    assert hub.mark(hub.on(inc)["id"]) is None and hub.mine(inc)["state"] == "on"
    hub.answer(inc, status="not_coming")
    assert hub.on(inc)                                          # it was on before the answer: never taken off


@pytest.mark.parametrize("who", ["console", "radio", "county"])
def test_once_taken_off_the_app_never_puts_it_back(hub, who):
    inc = going(hub)
    by = {"console": "person", "radio": "radio", "county": "county"}[who]
    hub.cad.store.set_unit_status(uid(hub.cad, CAR), "AV", "x", by=by)
    hub.answer(inc)
    hub.answer(inc, to="station")
    hub.answer(inc)
    assert hub.on(inc) is None and len(hub.rows()) == 1 and hub.mine(inc)["why"] == "removed"


# -- once an answer ------------------------------------------------------------------------------------------------


def test_a_retry_a_repeat_and_an_older_seq_write_nothing(hub):
    inc = going(hub)

    def stored():
        return (hub.lines(inc), [hub.cad.store.q(f"SELECT * FROM {t} ORDER BY rowid")
                                 for t in ("assignments", "app_units", "unit_history")])
    before = stored()
    for seq in (1, 1):
        hub.r.set_response(hub.ava, P1, inc["id"], {"status": "responding", "to": "scene", "seq": seq, "age_s": 3})
        hub.turn()
    hub.seq = 10
    hub.answer(inc)                                             # said again: already on
    hub.r.set_response(hub.ava, P1, inc["id"], {"status": "not_coming", "seq": 2, "age_s": 60})   # older: superseded
    hub.turn()
    assert stored() == before and hub.on(inc)


def test_a_second_phone(hub):
    inc = going(hub)
    hub.yes(phone=P2)
    hub.answer(inc, phone=P2)
    assert len(hub.rows()) == 1 and hub.on(inc)
    hub.r.set_response(hub.ava, P1, inc["id"], {"status": "not_coming", "seq": 9, "age_s": 3000})   # an earlier tap
    hub.turn()
    assert hub.on(inc)
    hub.answer(inc, phone=P2, status="not_coming")
    assert hub.on(inc) is None


def test_many_threads_write_once(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    ts = [threading.Thread(target=hub.cars.turn) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    hub.turn()
    assert len(hub.rows()) == 1 and len([x for x in hub.lines(inc) if x.startswith(CAR)]) == 1


def test_a_new_writer_and_a_lost_record_write_nothing_again(hub):
    inc = going(hub)
    hub.cad.unit_status(uid(hub.cad, CAR), {"status": "AV", "operator": "x"})
    hub.mdb.db.execute("DELETE FROM responder_units")
    hub.turn()
    assert len(hub.rows()) == 1 and hub.on(inc) is None


def test_a_standby_writes_nothing(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    hub.cad.may_write = lambda: False
    hub.cars.turn()
    assert hub.on(inc) is None


# -- a changed answer ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("change", [dict(status="not_coming"), dict(to="station"), dict(to="station", unit=RIG)])
def test_a_changed_answer_takes_it_off_as_cancelled_enroute(hub, change):
    inc = going(hub)
    aid = hub.on(inc)["id"]
    hub.answer(inc, **change)
    assert hub.on(inc) is None and status_of(hub.cad, CAR) == "CE" and hub.mark(aid)["confirmed_at"] is None
    assert any("App answer changed" in t for t in hub.lines(inc))
    assert not hub.cad.store.q("SELECT * FROM manual_edits WHERE incident_id = ? AND field LIKE 'unit:%'", (inc["id"],))
    if change.get("unit") is None:
        assert hub.mine(inc) == {"id": str(uid(hub.cad, CAR)), "name": CAR, "state": "off"}
    hub.answer(inc)                                             # ... and to the scene again: on again
    assert hub.on(inc) and status_of(hub.cad, CAR) == "RS"


def test_arrived_changes_nothing(hub):
    inc = going(hub)
    hub.answer(inc, status="arrived")
    assert hub.on(inc) and status_of(hub.cad, CAR) == "RS" and hub.mine(inc)["state"] == "on"


@pytest.mark.parametrize("confirm", ["board", "store_write_as_radio", "store_write_as_county", "listing", "readd"])
def test_a_confirmed_unit_is_never_taken_off_by_an_answer(hub, confirm):
    inc = going(hub)
    aid, unit = hub.on(inc)["id"], uid(hub.cad, CAR)
    if confirm == "board":
        hub.cad.unit_status(unit, {"status": "RS", "operator": "x"})
    elif confirm.startswith("store_write_as_"):               # the store's write only, not the radio's or county's code
        hub.cad.store.set_unit_status(unit, "RS", "x", by=confirm.rsplit("_", 1)[1])
    elif confirm == "listing":
        hub.cad.store.full_firm(inc["id"], unit)
    else:
        hub.cad.store.assign(inc["id"], [unit], "x", by="person")
    assert not hub.only(aid)
    when = hub.mark(aid)["confirmed_at"]
    if confirm == "board" or confirm.startswith("store_write_as_"):
        assert hub.on(inc)["enroute_at"] is not None            # a time they give is recorded as usual
    hub.clock.t += 50
    hub.cad.unit_status(unit, {"status": "RS", "operator": "x"})
    assert hub.mark(aid)["confirmed_at"] == when                # set once
    hub.answer(inc, status="not_coming")
    assert hub.on(inc)


def test_location_taken_back_sign_out_and_deactivation_leave_it_on(hub):
    inc = going(hub)
    hub.yes(on=False)
    hub.turn()
    assert hub.on(inc)
    hub.f.device_revoked(P1)
    hub.turn()
    assert hub.on(inc)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET active = 0, rig_unit = '' WHERE id = ?", (hub.ava,))
    hub.turn()
    assert hub.on(inc)


def test_taken_back_without_location_still_takes_it_off(hub):
    inc = going(hub)
    hub.yes(on=False)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc) is None


# -- the mark ------------------------------------------------------------------------------------------------------


def test_the_mark_stays_after_release_and_answers_for_cleared_rows(hub):
    inc = going(hub)
    aid = hub.on(inc)["id"]
    hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
    assert hub.mark(aid) and hub.only(aid)
    hub.cad.store.db.execute("DELETE FROM assignments WHERE id = ?", (aid,))
    assert hub.mark(aid) is None


@pytest.mark.parametrize("by", ["person", "county"])
def test_the_mark_goes_with_a_new_row_on_undo(hub, by):
    """An undo of an automatic release or close that puts the unit back with a new assignment row."""
    inc = going(hub)
    old = hub.on(inc)["id"]
    hub.cad.store.set_unit_status(uid(hub.cad, CAR), "AV", "x", by="radio")
    hub.cad.store.set_unit_status_on(uid(hub.cad, CAR), "DP", inc["id"], "x", by=by)
    new = hub.on(inc)["id"]
    assert new != old
    for key in ("person", "seq", "added_at"):
        assert hub.mark(new)[key] == hub.mark(old)[key]
    assert hub.mark(new)["confirmed_at"] is not None and not hub.only(new)


def test_the_mark_survives_two_events_merged(hub):
    inc = going(hub)
    kept = a_call(hub)
    aid = hub.on(inc)["id"]
    with hub.cad.store.tx() as db:
        hub.cad.sources._move_units(db, inc["id"], kept["id"], "x", hub.clock.t)
    assert hub.on(kept)["id"] == aid and hub.only(aid)


@pytest.mark.parametrize("old_app,kept_only", [(False, False), (True, True)])
def test_one_unit_on_both_of_two_merged_events(hub, old_app, kept_only):
    inc = going(hub)
    kept = a_call(hub)
    aid = hub.on(inc)["id"]
    if not old_app:
        hub.cad.store.full_firm(inc["id"], uid(hub.cad, CAR))
    with hub.cad.store.tx() as db:                              # (a second row for the unit: only a merge sees two)
        other = db.execute("INSERT INTO assignments (incident_id, unit_id, assigned_at) VALUES (?, ?, ?)",
                           (kept["id"], uid(hub.cad, CAR), hub.clock.t)).lastrowid
        db.execute("INSERT INTO app_units (assignment_id, person, seq, added_at) VALUES (?, ?, 7, ?)",
                   (other, hub.ava, hub.clock.t))
        hub.cad.sources._move_units(db, inc["id"], kept["id"], "x", hub.clock.t)
    assert hub.mark(aid) and hub.only(other) is kept_only


# -- to the station, with a rig ------------------------------------------------------------------------------------


def picked(hub, unit=RIG, *units):
    inc = a_call(hub, *units)
    hub.yes()
    hub.answer(inc, to="station", unit=unit)
    return inc


def test_a_picked_rig_waits_for_the_firehouse_then_goes_on_dispatched(hub):
    inc = picked(hub)
    assert hub.on(inc, RIG) is None and hub.mine(inc)["state"] == "waiting"
    hub.at(900, after=30)
    hub.turn()
    assert hub.on(inc, RIG) is None
    hub.house()
    a = hub.on(inc, RIG)
    assert status_of(hub.cad, RIG) == "DP" and times(a) == (None, None, None) and hub.only(a["id"])
    assert hub.on(inc) is None and not hub.rows(CAR)            # never the car
    assert hub.mine(inc) == {"id": str(uid(hub.cad, RIG)), "name": RIG, "state": "on"}


def test_arrived_is_not_being_at_the_firehouse(hub):
    inc = picked(hub)
    hub.answer(inc, to="station", status="arrived")
    assert hub.on(inc, RIG) is None and hub.mine(inc)["state"] == "waiting"


def test_never_responding_in_the_bay_then_on_their_word(hub):
    inc = picked(hub)
    hub.house()
    hub.f.say(hub.ava, P1, True)                                # tapped in the bay
    hub.turn()
    assert status_of(hub.cad, RIG) == "DP"
    hub.leave()
    assert status_of(hub.cad, RIG) == "DP"
    hub.f.say(hub.ava, P1, True)                                # "Are you in E60?" yes
    hub.turn()
    a = hub.on(inc, RIG)
    assert status_of(hub.cad, RIG) == "RS" and times(a) == (None, None, None)
    assert hub.mark(a["id"])["confirmed_at"] is not None
    hub.cad.unit_status(uid(hub.cad, RIG), {"status": "DP", "operator": "x"})
    hub.turn()
    assert status_of(hub.cad, RIG) == "DP"                      # one write an answer
    hub.answer(inc, status="not_coming")
    assert hub.on(inc, RIG)                                     # confirmed: it stays


def test_their_word_never_sets_a_status_back(hub):
    inc = picked(hub)
    hub.house()
    hub.cad.unit_status(uid(hub.cad, RIG), {"status": "ST", "operator": "x"})
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    assert status_of(hub.cad, RIG) == "ST" and hub.on(inc, RIG)


def test_a_rig_on_this_call_keeps_its_status_until_they_are_in_it(hub):
    inc = picked(hub, RIG, RIG)
    hub.house()
    a = hub.on(inc, RIG)
    assert status_of(hub.cad, RIG) == "DP" and hub.mark(a["id"]) is None and hub.mine(inc)["state"] == "on"
    hub.leave()
    hub.f.say(hub.ava, P1, True)
    hub.turn()
    assert status_of(hub.cad, RIG) == "RS" and hub.on(inc, RIG)["enroute_at"] is None


def test_a_changed_pick_takes_the_app_put_rig_off(hub):
    inc = picked(hub)
    hub.house()
    hub.answer(inc, to="station", unit=RIG_B)
    assert hub.on(inc, RIG) is None and status_of(hub.cad, RIG) == "AV"        # never left: as before, not CE
    hub.house()
    assert hub.on(inc, RIG_B) and status_of(hub.cad, RIG_B) == "DP"


def test_not_in_the_rig_before_it_went_on_puts_nothing_on(hub):
    inc = picked(hub)
    hub.at(5, after=60)
    hub.at(5)
    hub.f.say(hub.ava, P1, False)
    hub.turn()
    assert not hub.rows(RIG)


def test_location_taken_back_while_waiting_puts_nothing_on(hub):
    inc = picked(hub)
    hub.yes(on=False)
    hub.turn()
    assert hub.mine(inc)["why"] == "no_location" and not hub.rows(RIG)
    hub.yes()                                                   # allowed again: fixes from after it
    hub.turn()
    assert hub.mine(inc)["state"] == "waiting" and not hub.rows(RIG)
    hub.house()
    assert hub.on(inc, RIG)


def test_the_pick_ends_and_the_call_closes(hub):
    inc = picked(hub)
    hub.clock.t += 3601
    hub.turn()
    assert hub.mine(inc)["state"] == "not_put"
    hub.at(5)
    hub.at(5)
    hub.turn()
    assert not hub.rows(RIG)
    second = a_call(hub)
    hub.answer(second, to="station", unit=RIG)
    hub.cad.close(second["id"], {"disposition": "COMPLETE", "operator": "x"})
    hub.turn()
    assert hub.mine(second)["why"] == "call_over" and not hub.rows(RIG)


def test_a_rig_busy_or_out_of_service_by_the_time_they_arrive(hub):
    inc = picked(hub)
    other = a_call(hub, RIG)
    hub.house()
    assert hub.on(other, RIG) and hub.on(inc, RIG) is None and hub.mine(inc)["why"] == "busy"
    third = a_call(hub)
    hub.cad.unit_status(uid(hub.cad, RIG_B), {"status": "OS", "note": "x", "operator": "x"})
    hub.answer(third, to="station", unit=RIG_B)
    assert hub.on(third, RIG_B) is None and hub.mine(third)["why"] == "out_of_service"


def test_a_driver_who_is_no_chief_changes_nothing(hub):
    add(hub.cad, "Cy Sample", "cy@example.org")
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rank = 'lt' WHERE email = 'cy@example.org'")
    cy = str(person(hub.cad, "cy@example.org"))
    inc = a_call(hub)
    hub.yes(who=cy, phone="phone-cy")
    for kw in (dict(), dict(to="station", unit=RIG)):
        hub.answer(inc, who=cy, phone="phone-cy", **kw)
    hub.clock.t += 30
    hub.turn()
    assert not hub.cad.store.q("SELECT * FROM assignments") and hub.mine(inc, cy) is None


# -- the full department rule, the county, the radio ----------------------------------------------------------------


def county_hub(tmp_path):
    """A page accepted before the county's report (the early call), then the county's event."""
    rig = County(tmp_path)
    rig.cad.auto.set_mode("60control", "x")
    hub = Hub(tmp_path, rig.cad, rig.clock)
    iid = accept_first(rig)
    county(rig, units=("E9901",))
    assert rig.iid() == iid and rig.cad.auto.tracked(iid)
    hub.yes()
    return rig, hub, {"id": iid}


def test_an_early_call_stays_tracked_and_the_county_confirms_by_listing(tmp_path):
    rig, hub, inc = county_hub(tmp_path)
    hub.answer(inc)
    aid = hub.on(inc)["id"]
    assert hub.cad.auto.tracked(inc["id"]) and hub.only(aid)
    rig.change_(units=("E9901", CAR))
    assert not hub.only(aid) and len(hub.rows()) == 1


def test_the_countys_on_location_time_is_recorded(tmp_path):
    rig, hub, inc = county_hub(tmp_path)
    hub.answer(inc)
    rig.change_(units=("E9901", CAR), unit_times={CAR: {"on_location": hub.clock.t}})
    a = hub.on(inc)
    assert a["onscene_at"] is not None and status_of(hub.cad, CAR) == "OL" and not hub.only(a["id"])


def responding_without_a_time(tmp_path):
    rig, hub, inc = county_hub(tmp_path)
    hub.answer(inc)
    assert status_of(hub.cad, CAR) == "RS" and hub.on(inc)["enroute_at"] is None
    return rig, hub, inc


def county_left(rig, hub, at, on_location=None):
    hub.clock.t += 5
    times = {"responding": at, **({"on_location": on_location} if on_location else {})}
    rig.change_(units=("E9901", CAR), unit_times={CAR: times})


def recorded(hub, inc):
    return (hub.cad.store.q("SELECT * FROM auto_steps"), hub.cad.store.q("SELECT * FROM events"),
            hub.cad.store.q("SELECT * FROM unit_history"), status_of(hub.cad, CAR))


@pytest.mark.parametrize("by_hand", [False, True])
def test_the_countys_en_route_time_is_recorded(tmp_path, by_hand):
    rig, hub, inc = responding_without_a_time(tmp_path)
    if by_hand:
        hub.cad.auto.mark_units(inc["id"], [CAR], "Casey")
    went = hub.clock.t
    steps, _, history, _ = recorded(hub, inc)
    county_left(rig, hub, went)
    assert hub.on(inc)["enroute_at"] == went and status_of(hub.cad, CAR) == "RS"
    now = recorded(hub, inc)
    assert not [s for s in now[0] if s["unit"] == CAR and s["col"] == "enroute_at"] and now[2] == history
    with hub.cad.store.tx() as db:
        db.execute("UPDATE assignments SET enroute_at = NULL")
    county_left(rig, hub, went)                               # the same line, the next poll
    assert hub.on(inc)["enroute_at"] is None


def test_the_countys_en_route_time_from_while_the_rig_was_elsewhere_is_not_kept(tmp_path):
    rig, hub, inc = responding_without_a_time(tmp_path)
    made = hub.cad.store.incident(inc["id"])["created_at"]
    other = a_call(hub)
    with hub.cad.store.tx() as db:                            # on another call until well after this one was made
        db.execute("INSERT INTO assignments (incident_id, unit_id, assigned_at, cleared_at) VALUES (?, ?, ?, ?)",
                   (other["id"], uid(hub.cad, CAR), made, made + 1200))
    county_left(rig, hub, made + 120)
    assert hub.on(inc)["enroute_at"] is None


@pytest.mark.parametrize("dispatched", [False, True])
def test_the_countys_en_route_time_of_an_earlier_trip_is_not_kept(tmp_path, dispatched):
    rig, hub, inc = responding_without_a_time(tmp_path)
    since = hub.cad.store.incident(inc["id"])["created_at"]
    if dispatched:
        since = hub.clock.t
        with hub.cad.store.tx() as db:
            db.execute("UPDATE assignments SET dispatched_at = ?", (since,))
    county_left(rig, hub, since - 100)
    assert hub.on(inc)["enroute_at"] is None


def test_an_en_route_time_undone_on_purpose_does_not_come_back(tmp_path):
    rig, hub, inc = county_hub(tmp_path)
    hub.answer(inc)
    car = uid(hub.cad, CAR)
    with hub.cad.store.tx() as db:
        a = hub.on(inc)
        db.execute("INSERT INTO auto_steps (incident_id, at, made_at, kind, source, unit, unit_id, col, text, undone_at) "
                   "VALUES (?, ?, ?, 'status', 'county', ?, ?, 'enroute_at', 'x', ?)",
                   (inc["id"], hub.clock.t, hub.clock.t, CAR, car, hub.clock.t))
    county_left(rig, hub, hub.clock.t)
    assert a["enroute_at"] is None and hub.on(inc)["enroute_at"] is None


def test_only_the_county_fills_it(tmp_path):
    rig, hub, inc = responding_without_a_time(tmp_path)
    hub.cad.auto._unit_step(inc["id"], hub.cad.store.unit(uid(hub.cad, CAR)), "enroute", hub.clock.t, "x", "rig", "1")
    assert hub.on(inc)["enroute_at"] is None


def test_undo_of_a_later_step_keeps_the_countys_en_route_time(tmp_path):
    rig, hub, inc = responding_without_a_time(tmp_path)
    went = hub.clock.t
    county_left(rig, hub, went)
    county_left(rig, hub, went, on_location=hub.clock.t + 60)
    later = [s for s in hub.cad.store.q("SELECT * FROM auto_steps") if s["unit"] == CAR and s["col"] == "onscene_at"]
    hub.cad.auto.undo(later[-1]["incident_id"], later[-1]["id"], "Casey")
    a = hub.on(inc)
    assert a["onscene_at"] is None and a["enroute_at"] == went


def test_the_full_department_rule_neither_adds_nor_removes_it(tmp_path):
    rig = County(tmp_path)
    rig.cad.auto.set_mode("60control", "x")
    hub = Hub(tmp_path, rig.cad, rig.clock)
    hub.yes()
    rig.county()
    hub.answer({"id": rig.iid()}, to="station", unit=RIG)
    hub.house()
    aid = hub.on({"id": rig.iid()}, RIG)["id"]
    rig.clock.t += 40
    rig.paged()
    rig.clock.t += 100
    rig.tick()
    assert len(rig.rigs()) > 2 and rig.rigs().count(RIG) == 1 and hub.on({"id": rig.iid()}, RIG)["id"] == aid


# -- what the review of #1429 found --------------------------------------------------------------------------------


def test_a_time_another_hub_stamped_is_not_app_only(hub):
    inc = going(hub)
    aid = hub.on(inc)["id"]
    with hub.cad.store.tx() as db:                               # a rollback: code that knows no app_units
        db.execute("UPDATE assignments SET enroute_at = ? WHERE id = ?", (hub.clock.t, aid))
    assert not hub.only(aid)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc)


@pytest.mark.parametrize("other", [False, True])
def test_a_changed_answer_gives_the_placeholder_back(hub, other):
    inc = a_call(hub)
    hub.cad.store.assign(inc["id"], [uid(hub.cad, "DPT239")], "county", by="county")   # as the county's report does
    assert hub.on(inc, "DPT239")
    hub.yes()
    hub.answer(inc)
    assert hub.on(inc, "DPT239") is None
    if other:                                                    # a unit of the department really signs on too
        hub.cad.store.assign(inc["id"], [uid(hub.cad, RIG)], "x", status="RS", by="person")
    hub.answer(inc, status="not_coming")
    assert hub.on(inc) is None and bool(hub.on(inc, "DPT239")) is not other


def test_two_who_ask_for_one_rig(hub):
    inc = picked(hub)
    hub.house()
    hub.yes(who=hub.ben, phone=PB)
    hub.answer(inc, to="station", unit=RIG, who=hub.ben, phone=PB)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc, RIG)                                      # Ben's answer stands
    hub.answer(inc, who=hub.ben, phone=PB, status="not_coming")
    assert hub.on(inc, RIG) is None and status_of(hub.cad, RIG) == "AV"


def test_a_car_tied_to_somebody_else_during_the_call(hub):
    inc = going(hub)
    post(hub.cad, action="untie", id=int(hub.ava))
    post(hub.cad, action="untie", id=int(hub.ben))
    post(hub.cad, action="tie", id=int(hub.ben), unit=CAR)
    hub.yes(who=hub.ben, phone=PB)
    hub.answer(inc, who=hub.ben, phone=PB)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc)
    hub.answer(inc, who=hub.ben, phone=PB, status="not_coming")
    assert hub.on(inc) is None


@pytest.mark.parametrize("was", ["AQ", "AV", "CE"])
def test_a_rig_that_never_left_goes_back_to_what_it_was(hub, was):
    hub.cad.unit_status(uid(hub.cad, RIG), {"status": was, "operator": "x"})
    inc = picked(hub)
    hub.house()
    hub.answer(inc, status="not_coming")
    assert hub.on(inc, RIG) is None and status_of(hub.cad, RIG) == was


@pytest.mark.parametrize("car", [True, False])
def test_stopped_between_the_two_databases(hub, monkeypatch, car):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False, **({} if car else {"to": "station", "unit": RIG}))
    unit, keep = CAR if car else RIG, hub.cars._keep

    def stop(eff, person, card, uid_, state, *a, **kw):
        if state == "on":
            raise FencedWrite("stopped")
        keep(eff, person, card, uid_, state, *a, **kw)
    monkeypatch.setattr(hub.cars, "_keep", stop)
    hub.service.turn()
    if not car:
        hub.at(5, after=60)
        hub.at(5)
        hub.service.turn()
    hub.log.clear()
    assert hub.on(inc, unit)
    monkeypatch.undo()
    hub.clock.t += 200
    hub.turn()
    assert hub.mine(inc) == {"id": str(uid(hub.cad, unit)), "name": unit, "state": "on"}


@pytest.mark.parametrize("to", ["scene", "station"])
def test_arrived_with_a_destination_takes_no_rig_off(hub, to):
    inc = picked(hub)
    hub.house()
    hub.answer(inc, to=to, status="arrived")
    assert hub.on(inc, RIG) and hub.mine(inc)["state"] == "on"


def test_a_car_on_location_on_no_call_is_not_moved(hub):
    hub.cad.unit_status(uid(hub.cad, CAR), {"status": "OL", "operator": "x"})
    inc = going(hub)
    assert hub.on(inc) is None and status_of(hub.cad, CAR) == "OL" and hub.mine(inc)["why"] == "busy"
    assert any("on location, on no call: not moved" in t for t in hub.lines(inc))


# -- the guards ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("on", [True, False])
def test_the_flag_through_make_responders(tmp_path, on):
    cad, _ = make(tmp_path, tie=False)
    stop = threading.Event()
    stop.set()                                                   # its thread ends at once
    app = SimpleNamespace(mdb=MonitorDb(tmp_path / "hub.sqlite"), cad=cad, _stopping=stop)
    flags = {"responders": True, "rig_choice": True, "response_location": True, "chief_cars": on}
    service = make_responders(SimpleNamespace(cloud_role="hub"), app, Switches(lambda: True, lambda: flags),
                              log=lambda m: None)
    got = [service.cars, cad.follow.cars, cad.rigs.car]
    assert all(isinstance(x, ChiefCars) for x in got) if on else got == [None, None, None]


def test_the_picked_rigs_answer_has_an_age_limit(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, to="station", unit=RIG, age=121)
    hub.house()
    assert not hub.rows(RIG) and hub.mine(inc)["why"] == "too_late"


def test_an_inactive_account_puts_nothing_on(hub):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET active = 0 WHERE id = ?", (hub.ava,))
    hub.turn()
    assert not hub.cad.store.q("SELECT * FROM assignments")


def test_a_placeholder_is_nobodys_car_and_a_rig_not_ours_is_not_put_on(hub, monkeypatch):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE units SET kind = 'chief' WHERE name = 'DPT239'")
        db.execute("UPDATE operators SET rig_unit = 'DPT239' WHERE id = ?", (hub.ava,))
    assert hub.cars.car_of(AVA) is None and hub.cars.car_of(BEN) == uid(hub.cad, CAR2)
    inc = a_call(hub)
    hub.yes(who=hub.ben, phone=PB)
    hub.answer(inc, to="station", unit=RIG, who=hub.ben, phone=PB, turn=False)
    monkeypatch.setattr(hub.r.rigs, "ours", lambda: [])
    hub.turn()
    assert not hub.rows(RIG) and hub.mine(inc, hub.ben)["why"] == "failed"


def test_the_yes_must_be_on_the_answering_phone(hub):
    inc = a_call(hub)
    hub.yes(phone=P1)
    hub.answer(inc, phone=P2)
    assert hub.on(inc) is None and hub.mine(inc)["why"] == "no_location"


def test_a_call_closed_just_before_the_write_gets_nothing(hub, monkeypatch):
    inc = a_call(hub)
    hub.yes()
    hub.answer(inc, turn=False)
    assign = hub.cad.store.assign

    def closed_first(*a, **kw):
        hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
        return assign(*a, **kw)
    monkeypatch.setattr(hub.cad.store, "assign", closed_first)
    hub.turn()
    assert not hub.rows(CAR) and hub.mine(inc)["why"] == "call_over"


def test_confirmed_just_before_the_take_off_stays(hub, monkeypatch):
    inc = going(hub)
    hub.answer(inc, status="not_coming", turn=False)
    held = hub.cars._held

    def confirmed_first(*a):
        hub.cad.store.full_firm(inc["id"], uid(hub.cad, CAR))
        return held(*a)
    monkeypatch.setattr(hub.cars, "_held", confirmed_first)
    hub.turn()
    assert hub.on(inc) and status_of(hub.cad, CAR) == "RS"


def test_only_a_newer_answer_takes_off(hub, monkeypatch):
    inc = going(hub)
    standing = hub.cars._standing

    def older(card):
        return {p: {**r, "id": 0, "received_at": 0, "body": {"status": "not_coming"}}
                for p, r in standing(card).items()}
    monkeypatch.setattr(hub.cars, "_standing", older)
    hub.turn()
    assert hub.on(inc)


def test_a_rig_only_assumed_on_another_call_is_taken_and_goes_back(tmp_path):
    rig = County(tmp_path)
    rig.cad.auto.set_mode("60control", "x")
    hub = Hub(tmp_path, rig.cad, rig.clock)
    hub.yes()
    rig.county()
    rig.clock.t += 40
    rig.paged()
    rig.clock.t += 100
    rig.tick()
    old = {"id": rig.iid()}
    assert hub.on(old, RIG)
    second = a_call(hub)
    hub.answer(second, to="station", unit=RIG)
    hub.house()
    assert hub.on(second, RIG) and hub.on(old, RIG) is None
    hub.answer(second, status="not_coming")
    assert hub.on(second, RIG) is None and status_of(hub.cad, RIG) in ("AQ", "AV")


# -- the car's own place -------------------------------------------------------------------------------------------


def fix(hub, north=900, email=AVA, phone=P1):
    hub.clock.t += 10
    try:
        hub.cad.rigs.take({"lat": hub.home[0] + north / 111_000, "lon": hub.home[1], "at": hub.clock.t}, email, phone)
        return True
    except hub.cad.rigs.Refused as e:
        return e.code


def test_a_cars_place_is_given_at_once_only_while_allowed_near_and_on_a_call(hub):
    hub.cad.rigs.choose_phone(AVA, P1)
    inc = a_call(hub, CAR)
    assert fix(hub) == "off" and CAR not in hub.cad.positions()
    hub.yes()
    assert fix(hub) is True and CAR in hub.cad.positions()
    assert fix(hub, north=40_000) == "not_at_station" and CAR not in hub.cad.positions()
    assert fix(hub) is True
    hub.yes(on=False)
    assert CAR not in hub.cad.positions()
    hub.yes()
    assert fix(hub) is True
    hub.cad.unit_status(uid(hub.cad, CAR), {"status": "AV", "operator": "x"})
    assert not hub.cad.rigs.sharing(CAR).on and CAR not in hub.cad.positions()      # no way back to show
    assert hub.on(inc) is None


def test_a_cars_place_stays_shown_at_the_scene_and_standing_still(hub):
    """A chief's car is a unit of its own: what hides a person on their way (#1503) is not about it."""
    hub.cad.rigs.choose_phone(AVA, P1)
    a_call(hub, CAR)
    hub.yes()
    for _ in range(4):
        hub.clock.t += 180
        hub.cad.rigs.take({"lat": CALL[0], "lon": CALL[1], "at": hub.clock.t}, AVA, P1)
        assert CAR in hub.cad.positions()


def test_getting_another_rig_their_car_shows_nothing(hub):
    hub.cad.rigs.choose_phone(AVA, P1)
    a_call(hub, CAR)
    inc = a_call(hub)
    hub.yes()
    assert fix(hub) is True
    hub.answer(inc, to="station", unit=RIG)
    assert hub.cad.rigs.sharing(CAR).reason == "getting_other" and CAR not in hub.cad.positions()
    assert hub.f.over_tie(hub.ava, P1) and hub.f.my_rig(hub.ava, P1)["name"] == RIG


# -- the routes ----------------------------------------------------------------------------------------------------


def api(hub, chief=True):
    flags = {"rigs": True, "reads": True, "responders": True, "rig_choice": True, "response_location": True,
             "chief_cars": chief}
    ticks = iter(range(1, 10_000))
    v1 = V1(switches=Switches(lambda: True, lambda: flags), cad=hub.cad,
            resolver=lambda h: Principal(P1, AVA) if "Authorization" in h else None,
            limits=Limits(clock=lambda: float(next(ticks))), log=hub.log.append)

    def go(method, path, body=None):
        raw = None if body is None else json.dumps(body).encode()
        got, out, _, _ = v1.respond(method, path, "", {"Authorization": "a"}, read=lambda n: raw)
        assert got == 200, (got, out)
        return json.loads(out)
    return go


def test_the_app_asks_says_yes_and_is_told_what_became_of_it(hub):
    go = api(hub)
    inc = a_call(hub)
    assert go("GET", "/api/v1/snapshot")["rig_sharing"] == "unasked"
    said = go("PUT", "/api/v1/me/rig/sharing", {"on": True})
    assert said["rig_sharing"] == "on" and hub.cad.rigs.phone_of(CAR) == P1       # their yes chooses the car's phone
    fits("RigSharingResult", said)
    out = go("PUT", f"/api/v1/me/incidents/{inc['id']}/response",
             {"status": "responding", "to": "scene", "seq": 1, "age_s": 0})
    fits("ResponseResult", out)
    assert out["my_unit"]["state"] == "waiting"
    hub.turn()
    seen = go("GET", f"/api/v1/incidents/{inc['id']}/responders")
    fits("ResponseList", seen)
    assert seen["my_unit"] == {"id": str(uid(hub.cad, CAR)), "name": CAR, "state": "on"}
    snap = go("GET", "/api/v1/snapshot")
    assert (snap["my_rig"]["name"], snap["my_rig"]["share"]) == (CAR, True)
    hub.clock.t += 10
    got = go("PUT", "/api/v1/me/rig/position", {"fixes": [{"lat": 41.005, "lon": -73.67, "age_s": 0}]})
    fits("RigFixResult", got)
    assert got["kept"]


def test_off_is_as_today(tmp_path):
    hub = Hub(tmp_path)
    hub.service.cars = hub.f.cars = hub.cad.rigs.car = None
    go = api(hub, chief=False)
    inc = a_call(hub)
    assert "rig_sharing" not in go("GET", "/api/v1/snapshot")
    assert go("PUT", "/api/v1/me/rig/sharing", {"on": True})["rig_sharing"] is None
    out = go("PUT", f"/api/v1/me/incidents/{inc['id']}/response",
             {"status": "responding", "to": "scene", "seq": 1, "age_s": 0})
    hub.turn()
    assert "my_unit" not in out and "my_unit" not in go("GET", f"/api/v1/incidents/{inc['id']}/responders")
    assert not hub.cad.store.q("SELECT * FROM assignments")
    assert not hub.mdb.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'responder_units'").fetchall()


def test_an_older_database_gets_the_table_and_a_hub_without_it_is_unharmed(tmp_path):
    cad, clock = make(tmp_path, tie=False)
    with cad.store.tx() as db:
        db.execute("DROP TRIGGER app_units_gone")
        db.execute("DROP TABLE app_units")
    cad.store.shutdown()
    again, _ = make(tmp_path, clock=clock, tie=False)
    assert again.store.q("SELECT * FROM app_units") == []
    inc = call(again, RIG)                                      # a hub that knows no such table writes like this
    with again.store.tx() as db:
        db.execute("DELETE FROM assignments WHERE incident_id = ?", (inc["id"],))


def test_the_feature_needs_response_location(tmp_path):
    base = '[cloud]\nrole = "hub"\n\n[mobile]\nenabled = true\nfeatures = [%s]\n'
    path = tmp_path / "c.toml"
    path.write_text(base % '"auth", "responders", "rigs", "rig_choice", "chief_cars"')
    with pytest.raises(ConfigError, match="response_location"):
        load(path)


# -- the two databases' locks --------------------------------------------------------------------------------------


class Watched:
    """A lock that knows whether this thread holds it."""

    def __init__(self, lock, before=None):
        self.lock, self.before, self.mine = lock, before, threading.local()

    def held(self) -> bool:
        return getattr(self.mine, "n", 0) > 0

    def acquire(self, *args, **kw):
        if self.before and not self.held():
            self.before()
        got = self.lock.acquire(*args, **kw)
        if got:
            self.mine.n = getattr(self.mine, "n", 0) + 1
        return got

    def release(self):
        # (taken before the swap, by a thread still at work: freed all the same, or it hangs the next)
        self.mine.n = max(getattr(self.mine, "n", 0) - 1, 0)
        self.lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def test_the_two_locks_are_never_taken_both_ways_round(hub, monkeypatch):
    """A transaction of the hub's database is never begun under the CAD's lock, and the CAD's lock is never asked for
    inside one: two threads doing one each stop dispatch for good."""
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
    inc = going(hub)                                            # put on
    hub.answer(inc, status="not_coming")                        # taken off
    hub.answer(inc)
    hub.answer(inc, status="arrived")
    hub.answer(inc, to="station", unit=RIG)                     # a pick: waits, the firehouse, on, out
    hub.house()
    hub.answer(inc, status="arrived")
    hub.leave()
    hub.answer(inc, status="not_coming")
    later = a_call(hub)
    for status in ("responding", "arrived"):
        hub.answer(later, who=hub.ben, phone=PB, status=status, auto=True)
    hub.answer(later, who=hub.ben, phone=PB, status="withdrawn")
    hub.r.set_duty(hub.ava, P1, {"on": True, "seq": 900, "age_s": 0})
    assert not bad, sorted(set(bad))


def test_a_take_off_that_a_confirmation_overtakes_is_not_counted_as_the_apps(hub, monkeypatch):
    inc = going(hub)
    aid = hub.on(inc)["id"]
    took = hub.cars._took

    def and_confirmed(r):
        undo = took(r)
        hub.cad.unit_status(uid(hub.cad, CAR), {"status": "RS", "operator": "x"})
        return undo

    monkeypatch.setattr(hub.cars, "_took", and_confirmed)
    hub.answer(inc, status="not_coming")
    assert hub.on(inc) and aid not in hub.cars._ours()


def test_without_rig_follow_an_answer_that_put_nothing_on_holds_nothing(hub):
    inc = picked(hub)
    hub.house()
    assert hub.on(inc, RIG)
    hub.answer(inc, to="station", unit=RIG, who=hub.ben, phone=PB)     # no yes to sharing: never put on by it
    hub.answer(inc, status="not_coming")
    assert hub.on(inc, RIG) is None


@pytest.mark.parametrize("fails", ["app_undo", "set_unit_status", "_give_back"])
def test_a_take_off_that_fails_half_way_is_counted_only_if_the_unit_is_off(hub, monkeypatch, fails):
    inc = going(hub)
    aid = hub.on(inc)["id"]

    def boom(*a, **kw):
        raise RuntimeError("x")

    with monkeypatch.context() as m:
        if fails == "set_unit_status":
            m.setattr(hub.cad.store, "app_undo", lambda *a: False)
        m.setattr(hub.cars if fails == "_give_back" else hub.cad.store, fails, boom)
        hub.answer(inc, status="not_coming", turn=False)
        hub.service.turn()
    if fails == "_give_back":                               # it is off: the take-off stands
        assert hub.on(inc) is None and aid in hub.cars._ours()
    else:
        assert hub.on(inc) and aid not in hub.cars._ours()
    hub.log.clear()


def test_the_next_failed_look_repairs_a_take_off_left_written(hub):
    inc = going(hub)
    a = hub.on(inc)
    r = {"aid": a["id"], "person": hub.ava, "added_at": 0.0, "iid": inc["id"], "uid": a["unit_id"]}
    hub.cars._took(r)                                       # a task that stopped here
    hub.cars._took(r)()
    assert a["id"] not in hub.cars._ours()
