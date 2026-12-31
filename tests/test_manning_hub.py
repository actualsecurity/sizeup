"""Which rigs are manned (#1441), end to end: real duty, area, answers and an arrival, through the hub's own wiring into
GET /api/v1/units, the snapshot and the website's responders answer; and how many reads one look takes. Invented
people."""
import itertools
import json
import threading
import warnings
from types import SimpleNamespace

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.api.v1.wire import make_responders
from sizeup import responders as R
from sizeup.cloud.hubstore import MonitorDb
from sizeup.manning import FAIL_S, Manning
from tests.test_api_v1_rigs import fits
from tests.test_follow import AVA, P1
from tests.test_follow import Hub as FollowHub
from tests.test_responders import Blob, _nested, _two_cards
from tests.test_rig_location import CALL, RIG, TAB, add, call, make, person, uid

HQ = "PCFD Headquarters"


class Hub:
    def __init__(self, tmp_path):
        self.cad, self.clock = make(tmp_path, tie=False)
        self.cad.driver_lists = True
        stop = threading.Event()
        stop.set()                                              # its thread ends at once: turns are made here
        app = SimpleNamespace(mdb=MonitorDb(tmp_path / "hub.sqlite"), cad=self.cad, _stopping=stop)
        self.flags = {"reads": True, "responders": True, "area": True, "rigs": True, "rig_choice": True,
                      "driver_lists": True, "manning": True}
        self.log, self.ticks = [], itertools.count(1, 100)
        self.service = make_responders(SimpleNamespace(cloud_role="hub"), app,
                                       Switches(lambda: True, lambda: self.flags), log=self.log.append)
        self.r, self.mdb = self.service.responders, app.mdb
        self.r.clock, self.r.blob = self.clock, Blob()
        self.kept, self.told = self.service.manning, []
        self.kept.on_change = lambda: self.told.append(self.clock.t)
        self.house = next(f["id"] for f in self.cad.firehouses if f["name"] == HQ)
        self.seq = 0

    def member(self, name, *units):
        email = f"{name.lower().replace(' ', '.')}@example.org"
        add(self.cad, name, email)
        pid = str(person(self.cad, email))
        for unit in units:
            self.cad.settings.post("driver_lists", {"action": "add", "id": int(pid), "unit": unit, "operator": "x"})
        return SimpleNamespace(id=pid, email=email, phone=f"phone-{pid}", name=name)

    def next(self):
        self.seq += 1
        return self.seq

    def duty(self, who, on=True):
        self.r.set_duty(who.id, who.phone, {"on": on, "seq": self.next(), "age_s": 0,
                                            **({"place": self.house} if on else {})})

    def in_area(self, who):
        self.r.set_sharing(who.id, who.phone, {"sharing": "on", "seq": self.next(), "age_s": 0})
        self.r.report_area(who.id, who.phone, {"inside": True, "seq": self.next(), "age_s": 0})

    def answer(self, who, inc, status="responding", **body):
        said = {"status": status, "seq": self.next(), "age_s": 0, **body}
        self.r.set_response(who.id, who.phone, inc["id"], said, True)

    def turn(self):
        self.clock.t += 2
        self.service.turn()
        assert not [x for x in self.log if x.startswith("responders:")], self.log

    def call(self):
        return self.cad.create({"type": "STRU", "address": "100 Example Ave", "lat": CALL[0], "lon": CALL[1],
                                "operator": "x"})

    def get(self, who, path):
        v1 = V1(switches=Switches(lambda: True, lambda: self.flags), cad=self.cad,
                resolver=lambda h: Principal(who.phone, who.email), limits=Limits(clock=lambda: float(next(self.ticks))),
                log=self.log.append)
        status, out, _, _ = v1.respond("GET", path, "", {}, read=lambda n: None)
        assert status == 200, out
        return json.loads(out)

    def units(self, who):
        return {u["name"]: u for u in self.get(who, "/api/v1/units")["items"]}

    def website(self):
        got = self.service.console()["manning"]
        return {next(u["name"] for u in self.cad.store.units() if str(u["id"]) == k): v for k, v in got.items()}


@pytest.fixture
def hub(tmp_path):
    return Hub(tmp_path)


def test_duty_area_an_answer_and_an_arrival_reach_the_units_and_the_website(hub):
    ava, ben, cy = hub.member("Ava Sample", "E60"), hub.member("Ben Sample", "E61"), hub.member("Cy Sample", "L31")
    hub.cad.unit_station(uid(hub.cad, "E60"), {"station": HQ})
    hub.turn()
    assert not any("manning" in u for u in hub.units(ava).values())
    plain = hub.get(ava, "/api/v1/units")["rev"]

    hub.duty(ava)
    hub.in_area(ben)
    hub.turn()
    seen = hub.units(cy)
    assert seen["E60"]["manning"]["state"] == "manned"
    assert [p["name"] for p in seen["E60"]["manning"]["by"]] == ["Ava Sample"]
    assert seen["E61"]["manning"] == {"state": "could_be", "area": 1, "crew": 1} and "manning" not in seen["L31"]
    for u in seen.values():
        fits("Unit", u)
    assert hub.get(ava, "/api/v1/units")["rev"] != plain
    snap = hub.get(cy, "/api/v1/snapshot")
    assert next(u for u in snap["units"] if u["name"] == "E60")["manning"]["state"] == "manned"
    site = hub.website()
    assert [p["name"] for p in site["E60"]["by"]] == ["Ava Sample"] and "id" not in site["E60"]["by"][0]
    assert site["E61"] == {"state": "could_be", "area": 1, "crew": 1}
    assert len(hub.told) == 1

    inc = hub.call()
    hub.answer(cy, inc, to="station", place=hub.house, rig=str(uid(hub.cad, "L31")))
    hub.turn()
    got = hub.units(ava)["L31"]["manning"]
    assert got["state"] == "coming" and got["coming"][0]["person"]["name"] == "Cy Sample"
    hub.clock.t += 10
    hub.answer(cy, inc, status="arrived")
    hub.turn()
    assert hub.units(ava)["L31"]["manning"]["state"] == "manned"
    assert hub.website()["L31"]["state"] == "manned"

    hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
    hub.duty(ava, on=False)
    hub.turn()
    assert "manning" not in hub.units(cy)["L31"] and "manning" not in hub.units(cy)["E60"]


def test_duty_at_no_firehouse_mans_their_rig_only_while_the_area_has_them(hub):
    ava = hub.member("Ava Sample", "E60")
    hub.cad.unit_station(uid(hub.cad, "E60"), {"station": HQ})
    hub.kept.counted = lambda store, companies, rows=None: {int(ava.id): "E60"}     # their primary unit
    hub.r.set_duty(ava.id, ava.phone, {"on": True, "place": None, "seq": hub.next(), "age_s": 0})
    hub.turn()
    assert hub.units(ava)["E60"]["manning"]["state"] == "could_be"
    hub.in_area(ava)
    hub.turn()
    got = hub.units(ava)["E60"]["manning"]
    assert got["state"] == "manned" and [p["name"] for p in got["by"]] == ["Ava Sample"] and "area" not in got


def test_an_unmanned_rig_shows_who_is_there_for_it_and_one_out_of_service_does_not(hub):
    ava = hub.member("Ava Sample", "E60")
    hub.duty(ava)
    e60 = uid(hub.cad, "E60")
    hub.cad.unit_status(e60, {"status": "UNMANNED", "operator": "x"})
    hub.turn()
    assert hub.units(ava)["E60"]["manning"]["state"] == "manned"
    assert hub.units(ava)["E60"]["status"] == "UNMANNED"                  # it never changes the status
    hub.cad.unit_status(e60, {"status": "OS", "note": "x", "operator": "x"})
    hub.turn()
    assert "manning" not in hub.units(ava)["E60"]


def test_the_unit_a_person_counts_for_comes_from_one_function(hub):
    ava = hub.member("Ava Sample", "E60", "E61")
    hub.duty(ava)
    hub.turn()
    assert [hub.units(ava)[n]["manning"]["state"] for n in ("E60", "E61")] == ["could_be", "could_be"]
    hub.kept.counted = lambda store, companies, rows=None: {int(ava.id): "E61"}
    hub.duty(ava)
    hub.turn()
    assert hub.units(ava)["E61"]["manning"]["state"] == "manned"
    assert hub.units(ava)["E60"]["manning"]["state"] == "could_be"


def test_off_the_units_are_as_before(hub):
    ava = hub.member("Ava Sample", "E60")
    hub.duty(ava)
    hub.turn()
    hub.flags["manning"] = False
    assert not any("manning" in u for u in hub.units(ava).values())
    assert not any("manning" in u for u in hub.get(ava, "/api/v1/snapshot")["units"])


def test_the_reads_one_look_takes_with_60_people_and_20_answers(hub):
    people = [hub.member(f"Member {i:02d} Sample", "E60") for i in range(60)]
    for who in people[:20]:
        hub.duty(who)
    for who in people[20:40]:
        hub.in_area(who)
    inc = hub.call()
    for who in people[40:]:
        hub.answer(who, inc, to="station", place=hub.house, rig=str(uid(hub.cad, "E61")))
    hub.turn()

    def reads(work):
        seen = []
        dbs = (hub.cad.store.db, hub.mdb.db)
        for db in dbs:
            db.set_trace_callback(lambda sql: seen.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
        try:
            work()
        finally:
            for db in dbs:
                db.set_trace_callback(None)
        return len(seen)

    a_look = reads(lambda: hub.kept._work(hub.clock.t))
    an_idle_turn = reads(hub.kept.turn)
    a_get = reads(lambda: hub.kept.current())
    warnings.warn(f"manning reads: one look {a_look}, a turn with nothing new {an_idle_turn}, a get {a_get}")
    assert a_get == 0 and an_idle_turn <= 6
    assert a_look <= 400


# -- after the review: how the answers are gathered -----------------------------------------------------------------


def states(hub, kept=None):
    for _ in range(2):                                          # (an old area copy is read on a thread of its own)
        hub.clock.t += 2
        (kept or hub.kept).turn()
        if (kept or hub.kept)._reader is not None:
            (kept or hub.kept)._reader.join(5)
    names = {str(u["id"]): u["name"] for u in hub.cad.store.units()}
    return {names[k]: v["state"] for k, v in (kept or hub.kept).current().items()}


def test_an_answer_on_a_pages_card_still_counts_once_it_is_merged_into_the_countys_call(tmp_path):
    rig, hub, page, county = _two_cards(tmp_path)
    val = int(hub.id["val"])
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'E61' WHERE id = ?", (val,))
    kept = Manning(hub.r, hub.cad, counted=lambda store, companies, rows=None: {val: "E61"})
    hub.duty(who="val")
    hub.answer(page, "val", to="scene")
    assert states(hub, kept) == {}
    rig.cad.sources.merge_page(page, county, "Lt. Test")
    assert hub.listed(county) == [("Val", "responding")]
    assert states(hub, kept) == {}                                 # still going to the scene, not at the firehouse


def test_not_coming_to_a_second_call_leaves_the_first_answer_standing(hub):
    ava = hub.member("Ava Sample", "E60")
    hub.duty(ava)
    first, second = hub.call(), hub.call()
    hub.answer(ava, first, to="scene")
    assert states(hub) == {}
    hub.clock.t += 300
    hub.answer(ava, second, status="not_coming")
    assert states(hub) == {}
    hub.answer(ava, first, status="not_coming")                    # to the first too: back to what duty says
    assert states(hub) == {"E60": "manned"}


def test_two_open_calls_and_a_pick_that_outlasts_a_not_coming_elsewhere(hub):
    ava = hub.member("Ava Sample", "E60")
    first, second = hub.call(), hub.call()
    hub.answer(ava, first, to="station", place=hub.house, rig=str(uid(hub.cad, "E60")))
    hub.clock.t += 60
    hub.answer(ava, second, status="not_coming")
    assert states(hub) == {"E60": "coming"}


def test_an_answer_and_the_area_run_out(hub):
    ava, ben = hub.member("Ava Sample", "E60"), hub.member("Ben Sample", "E61")
    inc = hub.call()
    hub.answer(ava, inc, to="station", place=hub.house, rig=str(uid(hub.cad, "E60")))
    hub.in_area(ben)
    assert states(hub) == {"E60": "coming", "E61": "could_be"}
    hub.clock.t += max(R.RESPONDING_S, R.AREA_S)
    assert states(hub) == {}


def test_a_returning_rig_shows_nothing_for_an_hour_and_one_that_never_set_out_is_not_returning(hub):
    ava = hub.member("Ava Sample", "E60")
    e60 = uid(hub.cad, "E60")
    hub.duty(ava)
    home = hub.cad.eta.quarters_status
    for set_out in (False, True):
        inc = call(hub.cad, "E60")
        hub.clock.t += 60
        if set_out:
            hub.cad.unit_status(e60, {"status": "RS"})
            hub.clock.t += 60
        hub.cad.unit_status(e60, {"status": "AV"})
        assert hub.cad.store.unit(e60)["status"] != home
        assert states(hub) == ({} if set_out else {"E60": "manned"})   # only one that went has a way back
        hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})
    hub.clock.t += 3600
    assert states(hub) == {"E60": "manned"}


def test_a_failing_look_goes_on_without_the_area_and_in_the_end_serves_nothing(hub):
    ava, ben = hub.member("Ava Sample", "E60"), hub.member("Ben Sample", "E61")
    hub.duty(ava)
    hub.in_area(ben)
    assert states(hub) == {"E60": "manned", "E61": "could_be"}
    hub.r.blob.fail = True                                          # the area store: the rest is still worked out
    hub.clock.t += R.BLOB_RELOAD_S
    hub.duty(ava, on=False)
    assert states(hub) == {}
    assert [x for x in hub.log if x.startswith("manning: the area")] == ["manning: the area: Unavailable"]
    hub.r.blob.fail = False
    hub.duty(ava)
    hub.clock.t += 20
    assert states(hub) == {"E60": "manned", "E61": "could_be"}

    hub.kept._work = lambda now: (_ for _ in ()).throw(OSError("down"))      # nothing can be worked out
    told = len(hub.told)
    hub.duty(ava, on=False)
    for step in (2, FAIL_S):
        hub.clock.t += step
        with pytest.raises(OSError):
            hub.kept.turn()
    assert hub.kept.current() == {} and len(hub.told) == told + 1


# -- with location: the real "seen", "in the rig" and "Not in the rig" (#1380) --------------------------------------


@pytest.fixture
def rode(tmp_path):
    hub = FollowHub(tmp_path)
    hub.cad.driver_lists = True
    for unit in ("E60", "E61"):
        hub.cad.settings.post("driver_lists", {"action": "add", "id": int(hub.ava), "unit": unit, "operator": "x"})
    hub.kept = Manning(hub.r, hub.cad, follow=hub.f)
    return hub


def picked(hub, unit="E61", on="E60"):
    inc = call(hub.cad, on)
    hub.clock.t += 5
    hub.yes()
    hub.pick(inc, unit)
    return inc


def test_seen_at_the_firehouse_for_this_call_is_manned_and_for_another_call_is_not(rode):
    picked(rode)
    assert states(rode)["E61"] == "coming"
    rode.house()
    assert states(rode)["E61"] == "manned"
    second = call(rode.cad, "L31")
    rode.clock.t += 3600
    rode.pick(second, "E61")
    rode.at(3000)
    assert rode.mine()["phase"] == "on_way"
    assert states(rode)["E61"] == "coming"


def test_in_the_rig_it_has_left_with_them(rode):
    picked(rode)
    rode.house()
    rode.at(400)
    rode.at(700)
    rode.f.say(rode.ava, P1, True)
    assert rode.mine()["phase"] == "in_rig"
    assert "E61" not in states(rode)


def test_not_in_the_rig_is_noticed_at_once_and_is_for_its_own_call_only(rode):
    first = picked(rode)
    assert states(rode)["E61"] == "coming"
    rode.f.say(rode.ava, P1, False)                                 # on the way: nothing else changes
    assert "E61" not in states(rode)
    rode.cad.close(first["id"], {"disposition": "COMPLETE", "operator": "x"})
    rode.clock.t += 30 * 86400
    picked(rode, "E61", "L31")
    assert rode.mine()["share"] and states(rode)["E61"] == "coming"


# -- real company rigs (#1438) --------------------------------------------------------------------------------------


def test_with_real_company_rigs(hub):
    hub.cad.profiles = True
    ava, ben = hub.member("Ava Sample", "E60", "E61"), hub.member("Ben Sample", "E60", "E61")
    post = lambda section, **body: hub.cad.settings.post(section, {"operator": "x", **body})
    post("profiles", action="add", list="companies", name="Example Engine Co.", firehouse=hub.house)
    company = hub.cad.settings.profile_lists()["companies"][-1]["id"]
    for code in ("E60", "E61"):
        post("profiles", action="add_rig", list="companies", id=company, rig=code)
        hub.cad.unit_station(uid(hub.cad, code), {"station": HQ})
    for who in (ava, ben):
        post("profiles", action="assign", id=int(who.id), company=company, rank="", quals=[])
    hub.duty(ava)
    assert states(hub) == {"E60": "manned", "E61": "could_be"}
    post("rig_location", action="tie", id=int(ava.id), unit="E61")     # her phone's rig leaves: she may be on it
    hub.cad.unit_status(uid(hub.cad, "E61"), {"status": "RS"})
    assert states(hub) == {}
    hub.cad.unit_status(uid(hub.cad, "E61"), {"status": hub.cad.eta.quarters_status})
    assert states(hub) == {"E60": "manned", "E61": "could_be"}
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OS", "note": "x", "operator": "x"})
    assert states(hub) == {"E61": "manned"}


@pytest.mark.parametrize("how", ["their company's rig", "a unit set for them"])
def test_only_the_driver_list_makes_a_driver(hub, how):
    """Not the company, a rank, a qualification or the unit shown with them (#1678)."""
    hub.cad.profiles = True
    ava = hub.member("Ava Sample")
    post = lambda section, **body: hub.cad.settings.post(section, {"operator": "x", **body})
    post("profiles", action="add", list="companies", name="Example Engine Co.", firehouse=hub.house)
    company = hub.cad.settings.profile_lists()["companies"][-1]["id"]
    post("profiles", action="add_rig", list="companies", id=company, rig="E60")
    hub.cad.unit_station(uid(hub.cad, "E60"), {"station": HQ})
    by_hand = how == "a unit set for them"
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET company = ?, primary_unit = ?, rank = 'lieutenant', quals = 'ecc' WHERE id = ?",
                   ("" if by_hand else company, "E60" if by_hand else "", int(ava.id)))
        hub.cad.store.rev += 1
    hub.duty(ava)
    assert states(hub) == {}
    post("driver_lists", action="add", id=int(ava.id), unit="E60")
    assert states(hub) == {"E60": "manned"}


# -- after the second look ------------------------------------------------------------------------------------------


def test_not_in_the_rig_keeps_them_off_that_unit_until_they_say_something_new(rode):
    with rode.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'E61' WHERE id = ?", (int(rode.ava),))
    rode.kept.counted = lambda store, companies, rows=None: {int(rode.ava): "E61"}
    rode.cad.manning = rode.kept
    rode.r.set_duty(rode.ava, P1, {"on": True, "seq": 900, "age_s": 0})
    assert states(rode)["E61"] == "could_be"
    rode.cad.manning.not_in(rode.ava, "E61")
    assert "E61" not in states(rode)
    rode.clock.t += 60
    rode.r.set_duty(rode.ava, P1, {"on": True, "seq": 901, "age_s": 0})     # their next change of duty
    assert states(rode)["E61"] == "could_be"


def test_both_not_in_the_rig_taps_are_recorded(rode, tmp_path):
    rode.cad.manning = rode.kept
    picked(rode)
    rode.f.say(rode.ava, P1, False)
    assert rode.r._rows("SELECT person, unit FROM responder_not_in") == [(rode.ava, "E61")]
    assert "E61" not in states(rode)

    cad, _ = make(tmp_path / "tied")
    got = []
    cad.manning = SimpleNamespace(not_in=lambda person, unit: got.append(unit))
    cad.rigs.not_in_rig(RIG, TAB)
    assert got == ["E60"]


def test_a_rig_dispatched_again_on_the_way_back_still_shows_nothing(hub):
    ava = hub.member("Ava Sample", "E60")
    e60 = uid(hub.cad, "E60")
    hub.duty(ava)
    first = call(hub.cad, "E60")
    hub.cad.unit_status(e60, {"status": "RS"})
    hub.cad.unit_status(e60, {"status": "AV"})
    assert states(hub) == {}
    hub.cad.close(first["id"], {"disposition": "COMPLETE", "operator": "x"})
    call(hub.cad, "E60")
    assert states(hub) == {}
    hub.cad.unit_status(e60, {"status": hub.cad.eta.quarters_status})
    assert states(hub) == {"E60": "manned"}


def test_a_station_answer_lasts_a_day_and_to_the_scene_as_long_as_the_call(hub):
    ava, ben = hub.member("Ava Sample", "E60"), hub.member("Ben Sample", "E61")
    inc = hub.call()
    hub.answer(ava, inc, to="station", place=hub.house, rig=str(uid(hub.cad, "E60")))
    hub.answer(ava, inc, status="arrived")
    hub.answer(ben, inc, to="scene")
    hub.answer(ben, inc, status="arrived")
    assert states(hub) == {"E60": "manned"}
    hub.clock.t += R.DUTY_S
    hub.duty(ben)
    assert states(hub) == {}                                     # hers is over; he is still at the scene


def test_closed_calls_add_nothing_to_a_looks_reads(hub):
    ava = hub.member("Ava Sample", "E60")
    old = hub.call()                                                  # open the whole time
    hub.duty(ava)

    def closed(n):
        for _ in range(n):
            inc = hub.call()
            hub.answer(ava, inc, to="scene")
            hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})

    def reads():
        seen = []
        hub.cad.store.db.set_trace_callback(seen.append)
        hub.mdb.db.set_trace_callback(seen.append)
        try:
            hub.kept._work(hub.clock.t)
        finally:
            hub.cad.store.db.set_trace_callback(None)
            hub.mdb.db.set_trace_callback(None)
        return len(seen)

    closed(2)
    hub.turn()
    few = reads()
    closed(30)
    hub.turn()
    assert old and reads() == few


def test_an_answer_on_a_nested_card_that_is_then_dismissed_is_still_the_calls(tmp_path):
    rig, hub, page, county = _nested(tmp_path)
    val = int(hub.id["val"])
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'E61' WHERE id = ?", (val,))
    kept = Manning(hub.r, hub.cad, counted=lambda store, companies, rows=None: {val: "E61"})
    hub.duty(who="val")
    hub.answer(page, "val", to="scene")
    assert hub.listed(county) == [("Val", "responding")]           # (which links the two)
    rig.cad.dismiss(page, {"operator": "Lt. Test"})
    assert hub.listed(county) == [("Val", "responding")]
    assert states(hub, kept) == {}

def test_a_store_that_hangs_holds_up_no_look_and_a_failed_one_waits(hub):
    ava = hub.member("Ava Sample", "E60")
    hub.duty(ava)
    let_go, asked = threading.Event(), []

    def get():
        asked.append(hub.clock.t)
        let_go.wait(20)
        raise OSError("down")

    hub.r.blob.get = get
    hub.clock.t += R.BLOB_RELOAD_S
    hub.kept.turn()                                              # returns while the read hangs
    assert hub.kept.current() and len(asked) <= 1
    let_go.set()
    hub.kept._reader.join(5)
    for _ in range(4):
        hub.clock.t += 2
        hub.duty(ava)
        hub.kept.turn()
    assert len(asked) == 1
    hub.clock.t += 10
    hub.kept.turn()
    hub.kept._reader.join(5)
    assert len(asked) == 2


def tied(hub):
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'E61' WHERE id = ?", (int(hub.ava),))
    hub.kept.counted = lambda store, companies, rows=None: {int(hub.ava): "E61"}
    hub.cad.manning = hub.kept
    hub.r.set_duty(hub.ava, P1, {"on": True, "seq": 900, "age_s": 0})


def test_in_the_rig_takes_back_not_in_the_rig_from_either_tap(rode, tmp_path):
    rode.cad.manning = rode.kept
    picked(rode)
    rode.house()
    rode.f.say(rode.ava, P1, False)
    assert rode.r._rows("SELECT unit FROM responder_not_in") == [("E61",)]
    rode.f.say(rode.ava, P1, True)
    assert rode.r._rows("SELECT unit FROM responder_not_in") == []

    cad, _ = make(tmp_path / "tied")
    got = []
    cad.manning = SimpleNamespace(not_in=lambda p, u: got.append(("no", u)), in_rig=lambda p, u: got.append(("yes", u)))
    cad.rigs.not_in_rig(RIG, TAB)
    cad.rigs.choose_phone(RIG, TAB)
    assert got == [("no", "E60"), ("yes", "E60")]


def test_a_rig_that_has_left_takes_its_people_whatever_they_said(rode):
    tied(rode)
    rode.kept.counted = lambda store, companies, rows=None: {int(rode.ava): "E60"}
    rode.cad.settings.post("driver_lists", {"action": "add", "id": int(rode.ava), "unit": "L31", "operator": "x"})
    rode.kept.not_in(rode.ava, "E61")
    rode.cad.unit_status(uid(rode.cad, "E61"), {"status": "RS"})
    assert states(rode) == {}


def test_an_automations_arrived_does_not_lift_not_in_the_rig(rode):
    tied(rode)
    rode.kept.not_in(rode.ava, "E61")
    rode.clock.t += 60
    inc = call(rode.cad, "L31")
    said = {"status": "responding", "to": "scene", "seq": 901, "age_s": 0, "auto": True}
    with rode.r._tx() as db:                                        # (as an automation's row is stored)
        db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, applied, "
                   "body) VALUES (?, ?, ?, 901, 'x', ?, ?, 1, ?)",
                   (rode.ava, P1, f"call:{inc['id']}", rode.clock.t, rode.clock.t, json.dumps(said)))
    assert rode.kept._not_in() == {rode.ava: {"E61"}}


def test_a_fence_never_fails_the_tap(rode):
    rode.mdb.may_write = lambda: False
    rode.kept.not_in(rode.ava, "E61")
    rode.kept.in_rig(rode.ava, "E61")


# -- at a firehouse by location, with no tap (#1602) ---------------------------------------------------------------

def arrives(hub, who, ago=0.0):
    """Their phone, sharing on, says it is at HQ."""
    if hub.r.area(who.id, who.phone)["mine"]["sharing"] != "on":
        hub.r.set_sharing(who.id, who.phone, {"sharing": "on", "seq": hub.next(), "age_s": 0})
    hub.r.report_area(who.id, who.phone, {"inside": True, "at": hub.house, "for_s": ago, "seq": hub.next(), "age_s": 0})


def later(hub, seconds):
    hub.clock.t += seconds
    hub.r.reconcile()                  # (the service paces its own by real time)
    hub.turn()


def drivers(hub, **units):
    out = []
    for name, unit in units.items():
        who = hub.member(f"{name} Sample", unit)
        hub.cad.unit_station(uid(hub.cad, unit), {"station": HQ})
        out.append(who)
    return out


def named(got):
    return [p["name"] for p in got.get("by", [])]


def other_house(hub):
    return next(f["id"] for f in hub.cad.firehouses if f.get("id") and f["id"] != hub.house)


@pytest.mark.parametrize("before", ["nothing", "hand at no firehouse", "hand at another"])
def test_a_driver_at_a_firehouse_by_location_mans_the_rig_like_one_who_tapped(hub, before):
    ava, = drivers(hub, Ava="E60")
    if before != "nothing":
        place = None if before == "hand at no firehouse" else other_house(hub)
        hub.r.set_duty(ava.id, ava.phone, {"on": True, "place": place, "until": hub.clock() + 600, "seq": hub.next(),
                                            "age_s": 0})
        later(hub, 700)
    arrives(hub, ava)
    later(hub, 1)
    assert hub.units(ava)["E60"]["manning"] == {"state": "could_be", "area": 1}       # a number, no name
    later(hub, R.ARRIVE_S)
    got = hub.units(ava)["E60"]["manning"]
    assert got["state"] == "manned" and named(got) == ["Ava Sample"] and "area" not in got


def test_on_by_hand_at_no_firehouse_then_at_one_counts_there(hub):
    """By hand wins on the list; for the rigs, the firehouse their phone has them at counts."""
    ava, ben = drivers(hub, Ava="E60", Ben="E61")
    hub.duty(ben)
    hub.r.set_duty(ava.id, ava.phone, {"on": True, "place": None, "seq": hub.next(), "age_s": 0})
    later(hub, 60)
    assert hub.units(ben)["E61"]["manning"].get("crew") is None
    arrives(hub, ava)
    later(hub, R.ARRIVE_S)
    assert hub.units(ben)["E61"]["manning"]["crew"] == 1
    got = hub.units(ben)["E60"]["manning"]                       # the only rig on their list kept there
    assert got["state"] == "manned" and named(got) == ["Ava Sample"]
    mine = hub.r.duty(ava.id, ava.phone)["mine"]
    assert mine["place"] is None and "auto" not in mine and mine["until"] is not None
    hub.r.report_area(ava.id, ava.phone, {"inside": False, "at": "", "for_s": 0, "seq": hub.next(), "age_s": 0})
    later(hub, 60)
    assert hub.units(ben)["E61"]["manning"]["crew"] == 1         # it stays 30 minutes, as an automatic one does
    later(hub, R.LEAVE_S)
    assert hub.units(ben)["E61"]["manning"].get("crew") is None


def by_hand(hub, who, **said):
    hub.r.set_duty(who.id, who.phone, {"on": True, **said, "seq": hub.next(), "age_s": 0})


def state_of(hub, who):
    return hub.units(who)["E60"]["manning"]


def counted_at_hq(hub, who):
    """Manning E60 from HQ: the only rig on their list kept there counts its crew of one for E61."""
    got = state_of(hub, who)
    return got["state"] == "manned" and hub.r.counted_duty()[0][who.id] == hub.house


@pytest.mark.parametrize("tap", [
    {"until": 9},                          # a new end, sent without a place
    {"place": None},                       # "Not at a firehouse", as sent while the app was still finding them
])
def test_a_new_tap_that_still_says_no_firehouse_keeps_the_one_they_are_at(hub, tap):
    ava, = drivers(hub, Ava="E60")
    by_hand(hub, ava, place=None)
    arrives(hub, ava)
    later(hub, R.ARRIVE_S)
    assert counted_at_hq(hub, ava)
    if "until" in tap:
        tap = {"until": hub.clock() + 3600}
    by_hand(hub, ava, **tap)
    later(hub, 2)
    assert counted_at_hq(hub, ava)
    assert hub.r.duty(ava.id, ava.phone)["mine"]["place"] is None        # the list says what they said


@pytest.mark.parametrize("ago", [0, 3600])
def test_a_tap_after_the_stay_began_counts_there_too(hub, ago):
    """Within the five minutes, or long after arriving."""
    ava, = drivers(hub, Ava="E60")
    arrives(hub, ava, ago=ago)
    hub.clock.t += 60
    by_hand(hub, ava, place=None)
    later(hub, 1)
    assert hub.r.counted_duty()[0][ava.id] == (hub.house if ago else None)
    later(hub, R.ARRIVE_S)
    assert counted_at_hq(hub, ava)


@pytest.mark.parametrize("said", ["another firehouse", "off"])
def test_a_tap_that_names_a_firehouse_or_says_off_ends_it(hub, said):
    ava, = drivers(hub, Ava="E60")
    by_hand(hub, ava, place=None)
    arrives(hub, ava)
    later(hub, R.ARRIVE_S)
    if said == "off":
        hub.duty(ava, on=False)
    else:
        by_hand(hub, ava, place=other_house(hub))
    later(hub, 2)
    assert hub.r.counted_duty()[0].get(ava.id) != hub.house
    assert not hub.r._read()[0]["beside"]


def test_the_takeover_of_a_run_out_duty_does_not_lift_not_in_the_rig(hub):
    ava, = drivers(hub, Ava="E60")
    by_hand(hub, ava, place=hub.house, until=hub.clock() + 900)
    arrives(hub, ava)
    hub.clock.t += 60
    hub.kept.not_in(ava.id, "E60")
    later(hub, 2)
    off_it = hub.units(ava)["E60"].get("manning")
    later(hub, 900)
    assert hub.r.duty(ava.id, ava.phone)["mine"]["auto"]
    assert hub.units(ava)["E60"].get("manning") == off_it and (off_it or {}).get("state") != "manned"
    # ... and their leaving and coming back is a change of duty, as ever
    hub.r.report_area(ava.id, ava.phone, {"inside": True, "at": "", "for_s": 0, "seq": hub.next(), "age_s": 0})
    later(hub, 60)
    arrives(hub, ava)
    later(hub, 2)
    assert state_of(hub, ava)["state"] == "manned"


@pytest.mark.parametrize("hand", [False, True])
def test_a_report_that_only_confirms_does_not_rebuild_the_website_answer(hub, hand):
    ava, = drivers(hub, Ava="E60")
    if hand:
        by_hand(hub, ava, place=None)
    arrives(hub, ava)
    later(hub, R.ARRIVE_S)
    hub.clock.t += 5 - hub.clock.t % 5                  # (the answer is made again every 5 s whatever happens)
    hub.turn()                                          # ... 2 s on, and 2 more at the next
    before, version = hub.service.console(), hub.r.version()
    arrives(hub, ava, ago=hub.clock() - hub.r._read()[0]["people"][ava.id]["house_since"])
    hub.r.reconcile()
    hub.turn()
    assert hub.r.version() == version and hub.service.console() is before


def test_a_silent_phone_stops_counting_and_a_duty_by_hand_does_not(hub, monkeypatch):
    monkeypatch.setattr(R, "DUTY_COUNTS_S", 3600.0)             # counts for less long than it is shown
    ava, ben = drivers(hub, Ava="E60", Ben="E61")
    arrives(hub, ava)
    hub.duty(ben)
    later(hub, R.ARRIVE_S)
    assert hub.units(ben)["E60"]["manning"]["state"] == "manned"
    later(hub, 3600)
    assert hub.units(ben)["E60"]["manning"] == {"state": "could_be", "area": 1, "crew": 1}
    assert ava.id in [x["person"]["id"] for x in hub.r.duty(ben.id, ben.phone)["items"]]       # still shown
    assert hub.units(ben)["E61"]["manning"]["state"] == "manned"
    arrives(hub, ava, ago=3900)
    later(hub, 2)
    assert hub.units(ben)["E60"]["manning"]["state"] == "manned"


def test_the_website_lists_who_is_in_the_area_and_not_on_duty(hub):
    ava, ben, cy = hub.member("Ava Sample", "E60"), hub.member("Ben Sample", "E61"), hub.member("Cy Sample", "L31")
    hub.turn()
    assert hub.service.console()["area"] == []
    hub.in_area(ava)
    hub.in_area(ben)
    hub.duty(ben)
    hub.turn()
    got = hub.service.console()
    assert got["area"] == [{"name": "Ava Sample", "callsign": ""}]
    assert [x["name"] for x in got["duty"]] == ["Ben Sample"]
    hub.r.set_sharing(ava.id, ava.phone, {"sharing": "paused", "seq": hub.next(), "age_s": 0})
    assert hub.service.console()["area"] == []
    hub.in_area(cy)
    assert [x["name"] for x in hub.service.console()["area"]] == ["Cy Sample"]
    hub.clock.t += R.AREA_S
    assert hub.service.console()["area"] == []
    hub.flags["area"] = False
    assert "area" not in hub.service.console()


# -- the way back ---------------------------------------------------------------------------------------------------


def paged(hub, *units):
    """A call these rigs were put on; nothing has said any of them went."""
    inc = hub.call()
    hub.cad.store.assign(inc["id"], [uid(hub.cad, u) for u in units], "x")
    hub.clock.t += 60
    return inc


def closed(hub, inc):
    hub.clock.t += 60
    hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})


def went(hub, unit="E60", status="RS"):
    hub.cad.unit_status(uid(hub.cad, unit), {"status": status})


def app_said(hub, who, inc, unit="E60"):
    """"Responding with the rig": the rig shows Responding, with no time on the assignment."""
    e = uid(hub.cad, unit)
    hub.answer(who, inc, to="scene", rig=str(e))
    hub.cad.store.set_unit_status(e, "RS", "Example \u00b7 app answer", by="app")


def crew(hub):
    hub.r.scene = True                                   # "Responding with the rig" is taken (`rig_follow`)
    ava, ben = drivers(hub, Ava="E60", Ben="E61")
    hub.cad.unit_station(uid(hub.cad, "L31"), {"station": HQ})
    return ava, ben


def test_after_a_page_only_the_rig_that_went_is_taken_to_be_on_its_way_back(hub):
    ava, ben = crew(hub)
    cy = hub.member("Cy Sample", "L31")
    inc = paged(hub, "E60", "E61", "L31")
    went(hub, "L31")                                     # the one heard responding
    app_said(hub, ava, inc)                              # "responding with the rig": its row has no time
    row = hub.cad.store.one("SELECT enroute_at, onscene_at FROM assignments WHERE unit_id = ?", (uid(hub.cad, "E60"),))
    assert row == {"enroute_at": None, "onscene_at": None}
    closed(hub, inc)
    for who in (ava, ben, cy):
        hub.duty(who)
    assert states(hub) == {"E60": "manned", "E61": "manned"}


@pytest.mark.parametrize("home", [False, True])
def test_two_calls_one_after_the_other(hub, home):
    ava, ben = crew(hub)
    hub.duty(ava)
    first = paged(hub, "E60")
    went(hub)
    closed(hub, first)
    hub.clock.t += 60
    if home:
        went(hub, status=hub.cad.eta.quarters_status)
        went(hub, status="AV")
    hub.clock.t += 60
    closed(hub, paged(hub, "E60"))                      # nothing says it went on this one
    hub.clock.t += 60
    assert states(hub).get("E60") == ("manned" if home else None)
    assert states(hub, Manning(hub.r, hub.cad)).get("E60") == ("manned" if home else None)


@pytest.mark.parametrize("looks", [True, False])
def test_once_in_quarters_after_a_clear_it_is_back_until_its_next_call(hub, looks):
    ava, ben = crew(hub)
    hub.duty(ava)
    inc = paged(hub, "E60")
    went(hub)
    closed(hub, inc)
    hub.clock.t += 60
    assert "E60" not in states(hub)
    went(hub, status=hub.cad.eta.quarters_status)
    if looks:
        assert states(hub)["E60"] == "manned"
    hub.clock.t += 60
    went(hub, status="AV")
    assert states(hub)["E60"] == "manned"
    assert states(hub, Manning(hub.r, hub.cad))["E60"] == "manned"
    hub.clock.t += 60
    inc = paged(hub, "E60")
    went(hub)
    closed(hub, inc)
    hub.clock.t += 60
    assert "E60" not in states(hub)


@pytest.mark.parametrize("release", ["with the clear", "with the close"])
def test_quarters_set_by_the_release_does_not_bring_back_a_rig_that_went(hub, release):
    ava, ben = crew(hub)
    hub.duty(ava)
    home = hub.cad.eta.quarters_status
    inc = paged(hub, "E60")
    went(hub)
    if release == "with the clear":
        went(hub, status=home)                           # the county puts it "in service", the close comes after
        closed(hub, inc)
    else:
        went(hub, status="AV")
        closed(hub, inc)
        went(hub, status=home)
    hub.clock.t += 60
    went(hub, status="AV")                               # "available" on the air, still driving
    assert "E60" not in states(hub)


def test_quarters_set_by_slip_and_corrected_does_not_bring_it_back(hub):
    ava, ben = crew(hub)
    hub.duty(ava)
    inc = paged(hub, "E60")
    went(hub)
    closed(hub, inc)
    for status in (hub.cad.eta.quarters_status, "OL", "AV"):
        hub.clock.t += 60
        went(hub, status=status)
    assert "E60" not in states(hub)


def test_the_apps_own_in_quarters_does_not_bring_it_back(hub):
    ava, ben = crew(hub)
    hub.duty(ava)
    inc = paged(hub, "E60")
    went(hub)
    closed(hub, inc)
    hub.clock.t += 60
    hub.cad.store.set_unit_status(uid(hub.cad, "E60"), hub.cad.eta.quarters_status, "Example \u00b7 app", by="app")
    hub.clock.t += 60
    went(hub, status="AV")
    assert "E60" not in states(hub)


# -- "Not in the rig" said on a call ends with that call (#1677) --------------------------------------------------

def said_on_a_call(hub):
    """Ava counts for E61, which is out on a call, and she says she is not in it."""
    tied(hub)
    inc = call(hub.cad, "E61")
    hub.clock.t += 30
    hub.cad.unit_status(uid(hub.cad, "E61"), {"status": "RS"})
    hub.kept.not_in(hub.ava, "E61")
    assert "E61" not in states(hub)
    return inc


def over(hub, inc):
    hub.clock.t += 360
    hub.cad.close(inc["id"], {"disposition": "COMPLETE", "operator": "x"})


def in_quarters(hub):
    hub.clock.t += 600
    hub.cad.unit_status(uid(hub.cad, "E61"), {"status": hub.cad.eta.quarters_status})


def kept_off(hub):
    return hub.r._rows("SELECT unit FROM responder_not_in")


@pytest.mark.parametrize("looked_after", [5, 3 * 3600, 40 * 86400])          # (also the first look after a restart)
def test_not_in_the_rig_is_over_once_the_rig_is_off_that_call(rode, looked_after):
    over(rode, said_on_a_call(rode))
    rode.clock.t += looked_after
    in_quarters(rode)
    got = states(rode)
    assert kept_off(rode) == []
    assert looked_after > 86400 or got["E61"] == "could_be"       # (her duty by hand has run out by 40 days)


def test_the_rig_on_its_way_back_still_mans_nothing(rode):
    over(rode, said_on_a_call(rode))
    assert "E61" not in states(rode) and kept_off(rode) == []


def test_said_on_a_rig_put_on_no_call_stands(rode):
    tied(rode)
    over(rode, call(rode.cad, "E61"))
    rode.clock.t += 60
    rode.kept.not_in(rode.ava, "E61")                               # just after the clear: on no call
    in_quarters(rode)
    assert "E61" not in states(rode) and kept_off(rode) == [("E61",)]


def test_not_in_the_rig_survives_a_move_until_the_next_call_is_over(rode):
    said_on_a_call(rode)
    rode.clock.t += 60
    second = call(rode.cad, "L31")
    rode.cad.store.assign(second["id"], [uid(rode.cad, "E61")], "x")            # (#1689: the run goes on)
    assert "E61" not in states(rode) and kept_off(rode) == [("E61",)]
    over(rode, second)
    in_quarters(rode)
    assert states(rode)["E61"] == "could_be" and kept_off(rode) == []


def test_a_rig_cleared_and_put_on_another_call_later_lifts_it(rode):
    said_on_a_call(rode)
    rode.clock.t += 60
    rode.cad.unit_status(uid(rode.cad, "E61"), {"status": rode.cad.store.lists.status_for("free")})
    rode.clock.t += 60
    second = call(rode.cad, "L31")
    rode.cad.store.assign(second["id"], [uid(rode.cad, "E61")], "x")
    states(rode)
    assert kept_off(rode) == []


def test_a_clear_undone_before_the_look_keeps_it(rode):
    over(rode, said_on_a_call(rode))
    with rode.cad.store.tx() as db:                                 # (as a correction or a reopening leaves it)
        db.execute("UPDATE assignments SET cleared_at = NULL WHERE unit_id = ?", (uid(rode.cad, "E61"),))
    states(rode)
    assert kept_off(rode) == [("E61",)]


def test_two_on_one_rig_each_lift_with_the_call(rode):
    inc = said_on_a_call(rode)
    rode.kept.not_in("9999", "E61")
    over(rode, inc)
    states(rode)
    assert kept_off(rode) == []


def test_a_rig_put_on_and_taken_back_unmoved_is_off_the_call_too(rode):
    tied(rode)
    inc = call(rode.cad, "E61")
    rode.kept.not_in(rode.ava, "E61")
    rode.clock.t += 60
    rode.cad.unit_status(uid(rode.cad, "E61"), {"status": rode.cad.eta.quarters_status, "call": inc["id"]})
    assert states(rode)["E61"] == "could_be" and kept_off(rode) == []


def test_no_run_is_read_while_nobody_has_said_it(rode):
    tied(rode)
    asked = []
    real = rode.cad.store.runs_of
    rode.cad.store.runs_of = lambda *a: asked.append(a) or real(*a)
    states(rode)
    assert asked == []
