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
from sizeup.cloud.hubstore import MonitorDb
from tests.test_api_v1_rigs import fits
from tests.test_responders import Blob
from tests.test_rig_location import CALL, add, make, person, uid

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
