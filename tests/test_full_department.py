"""Full department rigs (sizeup/cad/fulldept.py). Synthetic only: a scripted county feed and made-up pages."""

from __future__ import annotations

import re
import time

import pytest

from sizeup.cad import lists as lists_mod
from sizeup.cad.store import CadError
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_dispatch_modes import AutoRig
from tests.test_incident_sources import T0, FakeFeed

ADDR = "412 Sample Road"
PC = ["E58", "E60", "E61", "E62", "E63", "E64", "TL2", "R40"]
PAGE = f"Port Chester Fire Department, respond to a fire alarm, {ADDR}."
PAGE_SAID = f"Port Chester Fire Department, full department, respond to a fire alarm, {ADDR}."
PAGE_UNITS = f"Port Chester Fire Department, Engine 60, Ladder 31, respond to a fire alarm, {ADDR}."
pytestmark = pytest.mark.hand_dispatch_gate


class R(AutoRig):
    def county(self, units=("DPT239",), eid="A1", location=ADDR, kind="ALARM/COMM", **kw):
        self.feed.put(eid, **{"type": kind, "location": location, "units": units,
                              "times": {"dispatched": self.clock.t}, **kw})
        self.poll()

    def paged(self, pid="p1", text=PAGE, depts=("Port Chester FD",), new=False):
        if new:
            self.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)
        return self.cad.from_monitor(self.monitor.on_page(pid, list(depts), parse(text), at=self.clock.t))

    def change_(self, eid="A1", **kw):
        self.feed.change(eid, **kw)
        self.poll()

    def on_call(self, eid="A1") -> list[str]:
        return sorted(a["name"] for a in self.inc(eid)["assignments"] if not a["cleared_at"])

    def rigs(self, eid="A1") -> list[str]:
        return [n for n in self.on_call(eid) if not n.startswith("DPT")]

    def lines(self, eid="A1") -> list[str]:
        return [e["text"] for e in self.inc(eid)["events"]]

    def full_lines(self, eid="A1") -> list[str]:
        return [t for t in self.lines(eid) if t.startswith("Full department:")]

    def person(self, name, status, **kw):
        return self.cad.unit_status(self.uid(name), {"status": status, "operator": "Lt. Test", **kw})

    def tick(self):
        self.cad.auto.sweep()

    def heard(self, name, text, t, tid):
        return self.radio(tid, t, text, rig=name, unit=name)


@pytest.fixture
def rig(tmp_path):
    return R(tmp_path)


def full(rig, eid="A1"):
    """The county's placeholder, then the page 34 s later."""
    rig.county(eid=eid)
    rig.at(34)
    rig.paged()


def second(rig, eid="B1", units=("DPT239",), dt=300, location="88 Invented Avenue", **kw):
    rig.at(dt)
    rig.county(units=units, eid=eid, location=location, **kw)


# -- the set -------------------------------------------------------------------------------------------------------


def test_a_paged_full_department_gets_the_set_with_one_line(rig):
    rig.county()
    assert rig.rigs() == []                                     # not before the page (nor 90 s)
    rig.at(34)
    rig.paged()
    assert rig.rigs() == sorted(PC) and "DPT239" in rig.on_call()
    assert all(rig.status(n) == "DP" for n in PC)
    assert rig.here("E60")["dispatched_at"] == T0 and rig.here("E60")["enroute_at"] is None
    assert rig.full_lines() == ["Full department: E58, E60, E61, E62, E63, E64, TL2, R40 dispatched"]
    assert not [t for t in rig.lines() if t.startswith("E60 ")]
    for n in ("E59", "L31", "R41", "E14", "L30", "2391", "U65", "M40"):
        assert rig.on(n) is None, n


def test_rye_brook_paged_gets_its_ladder(rig):
    rig.county(units=("DPT266",))
    rig.paged(depts=("Rye Brook FD",), text=PAGE.replace("Port Chester", "Rye Brook"))
    assert rig.rigs() == ["L30"]


def test_a_rig_the_county_lists_at_creation_means_those_only(rig):
    rig.county(units=("E60",))
    rig.at(34)
    rig.paged()
    assert rig.rigs() == ["E60"]
    rig.at(200)
    rig.tick()
    assert rig.rigs() == ["E60"]


def test_a_page_saying_full_department_is_full_despite_the_countys_rig(rig):
    rig.county(units=("E60",))
    rig.paged(text=PAGE_SAID)
    assert rig.rigs() == sorted(PC)


def test_a_page_naming_rigs_gets_those_only(rig):
    rig.county()
    rig.paged(text=PAGE_UNITS)
    rig.at(200)
    rig.tick()
    assert rig.rigs() == ["E60", "L31"] and not rig.full_lines()


def test_a_rig_signing_on_later_is_no_evidence_against_it(rig):
    rig.county()
    rig.change_(units=("DPT239", "E62"))
    rig.paged()
    assert rig.rigs() == sorted(PC)


def test_no_page_in_90_s_and_only_the_placeholder(rig):
    rig.county()
    rig.at(89)
    rig.tick()
    assert rig.rigs() == []
    rig.at(91)
    rig.cad.sources._full_rigs()                                # the sources' ticker
    assert rig.rigs() == sorted(PC) and len(rig.full_lines()) == 1


def test_no_page_and_a_rig_listed_waits(rig):
    rig.county(units=("DPT239", "E60"))
    rig.at(500)
    rig.tick()
    assert rig.rigs() == ["E60"]


@pytest.mark.parametrize("kind", ["MUTUAL AID", "NOTIF/DRILL", "ZZZ UNKNOWN"])
def test_never_on_mutual_aid_a_notification_or_no_type(rig, kind):
    rig.county(kind=kind)
    inc = rig.inc()
    if inc["status"] == "queued" and kind != "ZZZ UNKNOWN":
        rig.paged()
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


def test_never_in_pcfd_mode_or_switched_off(rig):
    rig.mode("pcfd")
    full(rig)
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


def test_the_switch(rig):
    assert rig.cad.settings_get()["dispatch"]["full_department"]["value"] is True
    rig.cad.settings_post("dispatch", {"action": "set", "key": "full_department", "value": False, "operator": "JD"})
    full(rig)
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []
    rig.cad.settings_post("dispatch", {"action": "reset", "key": "full_department", "operator": "JD"})
    rig.tick()
    assert rig.rigs() == []                                     # a call opened while it was off: never
    second(rig, eid="B1", dt=60)
    rig.at(200)
    rig.tick()
    assert rig.rigs("B1") == sorted(PC)


def test_a_restart_between_the_county_and_the_page(rig):
    from sizeup.cad.automode import AutoDispatch
    rig.county()
    rig.cad.auto = AutoDispatch(rig.cad, clock=rig.clock, log=lambda m: None)
    rig.at(34)
    rig.paged()
    assert rig.rigs() == sorted(PC)
    rig.cad.auto = AutoDispatch(rig.cad, clock=rig.clock, log=lambda m: None)
    rig.tick()
    assert len(rig.full_lines()) == 1 and rig.rigs() == sorted(PC)


def test_repeated_reports_and_pages_never_add_again(rig):
    full(rig)
    for i in range(3):
        rig.at(60 + i)
        rig.paged()
        rig.change_(comments=((rig.clock.t, f"note {i}"),))
        rig.tick()
    assert len(rig.full_lines()) == 1 and rig.rigs() == sorted(PC)
    rig.heard("E58", "Engine 58 returning to quarters", T0 + 70, "307-1-call_1-t0")
    rig.tick()
    assert rig.on("E58")["cleared_at"] and "E58" not in rig.rigs()   # came off: never put back


# -- pairs, out of service ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["OS", "UNMANNED"])
def test_the_first_of_a_pair_out_sends_the_second(rig, status):
    rig.person("TL2", status)
    rig.person("R40", status)
    full(rig)
    assert "L31" in rig.rigs() and "R41" in rig.rigs() and "TL2" not in rig.rigs() and "R40" not in rig.rigs()


def test_the_spare_engine_only_for_one_out_of_service_not_unmanned(rig):
    rig.person("E61", "UNMANNED")
    full(rig)
    assert "E61" not in rig.rigs() and "E59" not in rig.rigs()


def test_the_spare_engine_for_one_out_of_service(rig):
    rig.person("E61", "OS")
    full(rig)
    assert "E61" not in rig.rigs() and "E59" in rig.rigs()


def test_going_out_of_service_before_moving(rig):
    full(rig)
    rig.at(60)
    rig.person("TL2", "OS")
    rig.person("E62", "OS")
    assert "TL2" not in rig.rigs() and "E62" not in rig.rigs()
    assert "L31" in rig.rigs() and "E59" in rig.rigs()
    rig.tick()
    rig.person("TL2", "AV")                                      # back: the substitute stays
    assert "TL2" not in rig.rigs() and "L31" in rig.rigs()


@pytest.mark.parametrize("how", ["county", "radio", "person"])
def test_the_other_of_the_pair_takes_the_unmoved_one_off(rig, how):
    full(rig)
    rig.at(120)
    if how == "county":
        rig.change_(units=("DPT239", "L31"), unit_times={"L31": {"responding": T0 + 110}})
    elif how == "radio":
        rig.heard("L31", "Ladder 31 responding", T0 + 120, "307-2-call_2-t0")
    else:
        rig.put_on(rig.iid(), "L31", "RS")
    assert "L31" in rig.rigs() and "TL2" not in rig.rigs()
    assert rig.status("TL2") == "AV"
    assert [t for t in rig.lines() if t.endswith("TL2 taken off")] == ["L31 responding: TL2 taken off"]
    assert rig.cad.store.last_clears(0).get(rig.uid("TL2")) is None


def test_both_of_a_pair_moved_both_stay(rig):
    full(rig)
    rig.heard("TL2", "Tower Ladder 2 responding", T0 + 60, "307-3-call_3-t0")
    rig.put_on(rig.iid(), "L31", "RS")
    rig.tick()
    assert {"TL2", "L31"} <= set(rig.rigs())


def test_a_swap_undone_puts_it_back_for_good(rig):
    full(rig)
    rig.put_on(rig.iid(), "L31", "RS")
    step = next(s for s in rig.inc()["auto"]["steps"] if s["kind"] == "swap")
    rig.cad.auto_undo(rig.iid(), {"step": step["id"], "operator": "Lt. Test"})
    rig.tick()
    assert {"TL2", "L31"} <= set(rig.rigs())


# -- a later page ----------------------------------------------------------------------------------------------------


def test_the_initial_page_read_again_corrects_it(rig):
    full(rig)
    rig.at(90)
    rig.paged("p1", PAGE_UNITS)
    assert rig.rigs() == ["E60", "L31"]
    assert rig.status("E58") == "AV"
    rig.tick()
    assert rig.rigs() == ["E60", "L31"]
    rig.at(120)
    rig.paged("p3", PAGE_SAID)                                  # a later full department page adds the set
    assert set(rig.rigs()) >= {"E58", "E60", "E61", "L31", "R40"}
    assert "TL2" not in rig.rigs()                              # L31 is on it now


# -- two calls -------------------------------------------------------------------------------------------------------


def test_the_county_listing_it_on_another_call_takes_it(rig):
    full(rig)
    second(rig, units=("TL2", "E60"))
    assert rig.rigs("B1") == ["E60", "TL2"]
    assert "E60" not in rig.rigs() and "L31" in rig.rigs()      # the pair's other in its place on the first
    assert rig.cad.store.last_clears(0).get(rig.uid("E60")) is None


def test_a_newer_full_department_takes_them_and_an_older_one_never_steals_back(rig):
    full(rig)
    second(rig)
    rig.at(334)
    rig.paged("p9", PAGE.replace(ADDR, "88 Invented Avenue"), new=True)
    assert {"E58", "E60", "TL2", "R40"} <= set(rig.rigs("B1"))
    rig.tick()
    rig.tick()
    assert "E60" not in rig.rigs() and "E60" in rig.rigs("B1")
    assert {"L31", "R41"} <= set(rig.rigs())


def test_a_rig_that_moved_stays(rig):
    full(rig)
    rig.heard("E60", "Engine 60 responding", T0 + 60, "307-4-call_4-t0")
    second(rig, units=("E60",))
    assert "E60" in rig.rigs() and "E60" not in rig.rigs("B1")


def test_responding_with_two_calls_open_is_not_tied_to_the_first(rig):
    full(rig)
    second(rig, units=("E62",))
    rig.heard("E58", "Engine 58 responding", T0 + 320, "307-5-call_5-t0")
    assert rig.status("E58") == "DP" and rig.here("E58")["enroute_at"] is None
    assert [h["unit"] for h in rig.cad.status_hints()] == ["E58"]


def test_responding_with_only_the_new_call_recent_moves_it(rig):
    full(rig)
    second(rig, units=("E62",), dt=3000)
    rig.heard("E58", "Engine 58 responding", T0 + 3020, "307-6-call_6-t0")
    assert rig.here("E58", "B1") and rig.status("E58") == "RS" and rig.here("E58") is None


def test_a_person_assigns_it_elsewhere(rig):
    full(rig)
    second(rig, units=("E62",))
    rig.put_on(rig.iid("B1"), "TL2")
    rig.tick()
    assert rig.here("TL2", "B1") and "L31" in rig.rigs()


def test_it_is_offered_to_the_phone_app_and_the_recommendation(rig):
    from sizeup.responders import CadRigs
    full(rig)
    second(rig, units=("E62",))
    names = [u["name"] for u in CadRigs(rig.cad).available({rig.iid("B1")})]
    assert "E60" in names and "TL2" in names
    rig.heard("E60", "Engine 60 responding", T0 + 9000, "307-7-call_7-t0")
    assert rig.cad.store.unit(rig.uid("TL2"))["assumed"] is True


def test_the_calls_own_rows_say_which_rigs_are_only_assumed(rig):
    """What the console and the app draw lighter: one flag, the same on every list, gone once the rig is really on it."""
    from sizeup.cad import mapview
    full(rig)

    def said():
        store, iid = rig.cad.store, rig.iid("A1")
        rows = {"call": rig.cad.full(iid)["assignments"],
                "list": next(i for i in store.incidents() if i["id"] == iid)["assignments"],
                "lean": next(i for i in store.incidents_lean() if i["id"] == iid)["assignments"],
                "card": next(o for o in mapview.overview(store.incidents()) if o["id"] == iid)["units"]}
        got = {k: sorted(a["name"] for a in v if a.get("assumed") is True) for k, v in rows.items()}
        assert all(a.get("assumed", True) is True for v in rows.values() for a in v)          # (true or not there)
        got["units"] = sorted(u["name"] for u in store.units() if u["assumed"])
        assert all(v == got["units"] for v in got.values()), got
        return got["units"]
    assert said() == sorted(PC)
    rig.person("E60", "RS")                                       # it goes
    assert said() == sorted(set(PC) - {"E60"})
    rig.at(40)
    rig.change_(units=("DPT239", "E61"))                          # the county names it
    assert said() == sorted(set(PC) - {"E60", "E61"})


# -- the end, undo, people ------------------------------------------------------------------------------------------


def test_the_countys_in_service_closes_it_with_the_set_unmoved(rig):
    full(rig)
    rig.at(600)
    rig.change_(times={"dispatched": T0, "in_service": T0 + 590})
    inc = rig.inc()
    assert inc["status"] == "closed" and rig.on_call() == []
    assert not any("close?" in t for t in rig.lines())
    assert all(rig.status(n) == "AV" for n in PC) and rig.cad.store.last_clears(0).get(rig.uid("E60")) is None
    rig.at(640)
    rig.paged()                                                 # a late page: nothing
    rig.tick()
    assert rig.on_call() == []
    rows = rig.cad.history.q if False else None
    from sizeup.cad import export
    assert "E60" not in export.incidents_csv(rig.cad.store).decode("utf-8-sig")


def test_undo_of_the_close_puts_them_back(rig):
    full(rig)
    rig.at(600)
    rig.change_(times={"dispatched": T0, "in_service": T0 + 590})
    rig.cad.auto_undo(rig.iid(), {"step": rig.step("close")["id"], "operator": "Lt. Test"})
    rig.tick()
    assert rig.rigs() == sorted(PC)


def test_one_undo_takes_the_set_off_and_it_stays_off(rig):
    full(rig)
    rig.heard("E60", "Engine 60 responding", T0 + 60, "307-8-call_8-t0")
    rig.cad.auto_undo(rig.iid(), {"step": rig.step("full")["id"], "operator": "Lt. Test"})
    assert rig.rigs() == ["E60"] and rig.status("E58") == "AV" and "DPT239" not in rig.rigs()
    rig.at(120)
    rig.paged("p2", PAGE_SAID)
    rig.tick()
    assert rig.rigs() == ["E60"]
    with pytest.raises(CadError):
        rig.cad.auto_undo(rig.iid(), {"step": 99999, "operator": "Lt. Test"})


def test_a_persons_removal_and_status_are_left_alone(rig):
    full(rig)
    rig.person("E58", "AV")
    rig.person("TL2", "AV")
    rig.tick()
    rig.paged("p2", PAGE_UNITS)
    rig.paged("p3", PAGE_SAID)
    assert "E58" not in rig.rigs() and "TL2" not in rig.rigs() and "L31" in rig.rigs()


def test_the_placeholder_stays_until_a_unit_signs_on(rig):
    full(rig)
    assert "DPT239" in rig.on_call()
    rig.heard("E60", "Engine 60 responding", T0 + 60, "307-9-call_9-t0")
    assert "DPT239" not in rig.on_call()


# -- what an assumed rig is not ------------------------------------------------------------------------------------


def test_an_assumed_rig_pulls_in_no_radio_and_shares_nothing(rig):
    full(rig)
    iid = rig.iid()
    assert rig.radio("307-30-call_30-t0", T0 + 40, "Engine 63, checking the hydrant", rig="E63", unit="E63") == []
    assert rig.cad.rigs.sharing("E63").reason != "on_call"
    assert not rig.cad.rigs.sharing("E63").on
    rig.heard("E63", "Engine 63 responding", T0 + 60, "307-31-call_31-t0")
    assert "307-31-call_31-t0" in rig.links(iid)


def test_the_data_files_rigs_exist(rig):
    L = rig.cad.lists
    for x in L.full_department.values():
        for c in [*x["always"], *x["spare_for_engines"], *(c for p in x["pairs"] for c in p)]:
            assert c in L.units


@pytest.mark.parametrize("bad", [[], {"Port Chester": {"pairs": [["TL2"]]}}, {"Port Chester": {"never": []}},
                                 {"Port Chester": {"always": ["E60", "E60"]}}])
def test_a_bad_block_is_refused(bad):
    d = lists_mod.read()
    d["full_department"] = bad
    with pytest.raises(lists_mod.ListsError):
        lists_mod.build(d, "test")


def test_the_maps_keep_it_in_quarters_until_it_is_en_route(rig):
    from sizeup.cad.mapview import is_placeholder
    for n in PC:
        rig.cad.unit_station(rig.uid(n), {"station": "PCFD Headquarters"})
    from sizeup.cad.routes import Routes
    rig.cad.routes = Routes(lambda: None, lambda: rig.cad.eta, firehouses=lambda: rig.cad.firehouses, clock=rig.clock,
                            log=lambda m: None)
    before = {m["unit"]: (m["place"], m["lon"], m["lat"]) for m in rig.cad.state()["map"]["markers"]}
    rig.county()
    with rig.cad.store.tx() as db:                               # the call has a map point
        db.execute("UPDATE incidents SET lat = 41.0, lon = -73.67")
    rig.at(34)
    rig.paged()
    assert rig.rigs() == sorted(PC)
    mp = rig.cad.state()["map"]
    got = {m["unit"]: m for m in mp["markers"] if not is_placeholder(m)}
    for n in PC:
        assert n in got
        assert (got[n]["place"], got[n]["lon"], got[n]["lat"]) == before[n] and got[n]["line_to"] is None, n
    assert not [r for r in mp["routes"] if r["unit"] in PC]
    assert rig.cad.locations()["E60"]["where"] == "station"
    rig.heard("E60", "Engine 60 responding", T0 + 60, "307-40-call_40-t0")
    m = next(m for m in rig.cad.state()["map"]["markers"] if m["unit"] == "E60")
    assert m["line_to"] and not m.get("assumed")
    assert [r for r in rig.cad.state()["map"]["routes"] if r["unit"] == "E60" and r["eta_s"]]


def test_a_rig_changed_in_settings_to_another_response_is_skipped(rig):
    rig.cad.settings_post("units", {"action": "edit", "code": "E60", "unit": {"response": "agency"}, "operator": "JD"})
    full(rig)
    assert rig.rigs() == sorted(set(PC) - {"E60"})


# -- the independent review of 5d6705ca ------------------------------------------------------------------------------

RB_PAGE = f"Rye Brook Fire Department, respond to a fire alarm, {ADDR}."
CHIEFS = ("Port Chester · Fire · Chiefs",)


HIGHWAY = "I-999 SB MM 12.6"


def run(rig, eid, units, town, dt=0):
    """Another town's run of one call (cross town: its own county event, the same highway marker)."""
    rig.at(dt)
    rig.county(eid=eid, units=units, location=f"{HIGHWAY} {town}")


def sdept(rig, iid=None):
    return sorted(a["name"] for a in rig.cad.full(iid or rig.iid())["assignments"]
                  if not a["cleared_at"] and not a["name"].startswith("DPT"))


def two_towns(rig, first, second, towns=("PORT CHESTER", "RYE BROOK"), dt=20):
    run(rig, "C1", first, towns[0])
    run(rig, "C2", second, towns[1], dt=dt)
    assert rig.iid("C1") == rig.iid("C2")
    return rig.iid("C1")


def test_two_towns_a_named_run_first_and_a_full_page_for_the_other(rig):
    iid = two_towns(rig, ("DPT266", "L30"), ("DPT239",), towns=("RYE BROOK", "PORT CHESTER"))
    rig.at(40)
    rig.paged(text=f"Port Chester Fire Department, respond to a fire alarm, I 999 southbound mile marker 12.6.")
    assert sdept(rig, iid) == sorted([*PC, "L30"])


def test_two_towns_placeholders_and_no_page_get_both_sets(rig):
    iid = two_towns(rig, ("DPT239",), ("DPT266",))
    rig.at(120)
    rig.tick()
    assert sdept(rig, iid) == sorted([*PC, "L30"])


def test_two_towns_each_judged_by_its_own_run(rig):
    iid = two_towns(rig, ("DPT266",), ("DPT239", "E60"), towns=("RYE BROOK", "PORT CHESTER"))
    rig.at(100)
    rig.tick()
    assert sdept(rig, iid) == ["E60", "L30"]


def test_a_run_joining_later_waits_its_own_90_s(rig):
    iid = two_towns(rig, ("DPT239",), ("DPT266",), dt=200)
    rig.at(260)
    rig.tick()
    assert "L30" not in sdept(rig, iid)
    rig.at(295)
    rig.tick()
    assert "L30" in sdept(rig, iid)


def test_a_later_page_naming_a_rig_adds_it_and_takes_nothing_off(rig):
    full(rig)
    rig.at(200)
    rig.paged("p2", f"Port Chester Fire Department, Ladder 31, respond to a fire alarm, {ADDR}.")
    rig.tick()
    assert rig.rigs() == sorted([*PC, "L31"])
    rig.heard("L31", "Ladder 31 responding", T0 + 230, "307-50-call_50-t0")
    rig.tick()
    assert "L31" in rig.rigs() and "TL2" not in rig.rigs()      # it moved: the pair's swap


def test_the_first_page_after_the_90_s_set_narrows_it(rig):
    rig.county()
    rig.at(100)
    rig.tick()
    assert rig.rigs() == sorted(PC)
    rig.at(110)
    rig.paged("p1", PAGE_UNITS)
    assert rig.rigs() == ["E60", "L31"]


def test_a_merged_call_keeps_one_set_and_its_undo(rig):
    full(rig)
    old = rig.iid()
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue", units=("DPT239",))
    kept = rig.iid("B1")
    rig.at(70)
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("DPT239",), aliases=["A1"],
                 times={"dispatched": T0 + 60})
    rig.poll()
    assert rig.cad.store.incident(old)["status"] == "closed"
    rig.tick()
    assert sdept(rig, kept) == sorted(PC)
    step = next(s for s in rig.cad.full(kept)["auto"]["steps"] if s["kind"] == "full" and not s["undone"])
    rig.cad.auto_undo(kept, {"step": step["id"], "operator": "Lt. Test"})
    rig.tick()
    assert sdept(rig, kept) == []


def test_a_persons_undo_is_never_undone_by_a_fold(rig):
    full(rig)
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue", units=("DPT239",))
    kept = rig.iid("B1")
    rig.at(160)
    rig.tick()                                                   # the newer call takes them
    step = next(s for s in rig.cad.full(kept)["auto"]["steps"] if s["kind"] == "full")
    rig.cad.auto_undo(kept, {"step": step["id"], "operator": "Lt. Test"})
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("DPT239",), aliases=["A1"],
                 times={"dispatched": T0 + 60})
    rig.poll()
    rig.tick()
    assert sdept(rig, kept) == []


def test_undo_takes_the_substitutes_and_the_spare_too(rig):
    full(rig)
    rig.at(60)
    rig.person("TL2", "OS")
    rig.person("E62", "OS")
    assert {"L31", "E59"} <= set(rig.rigs())
    rig.cad.auto_undo(rig.iid(), {"step": rig.step("full")["id"], "operator": "Lt. Test"})
    rig.tick()
    assert rig.rigs() == []


@pytest.mark.parametrize("said", ["Engine 60 returning to quarters", "Engine 60 in service"])
def test_a_rig_heard_going_back_evidently_went(rig, said):
    from sizeup.cad import export
    full(rig)
    rig.heard("E60", said, T0 + 60, "307-51-call_51-t0")
    assert "E60" not in rig.rigs()
    assert "E60" in export.incidents_csv(rig.cad.store).decode("utf-8-sig")


def test_a_person_setting_it_available_does_not_make_it_have_gone(rig):
    from sizeup.cad import export
    full(rig)
    rig.person("E60", "AV")
    assert "E60" not in export.incidents_csv(rig.cad.store).decode("utf-8-sig")


def test_never_more_than_10_minutes_after_the_dispatch(rig):
    rig.county()
    rig.at(700)
    rig.paged()
    rig.tick()
    assert rig.rigs() == []


def test_never_on_a_call_opened_while_the_switch_was_off(rig):
    post = {"action": "set", "key": "full_department", "operator": "JD"}
    rig.cad.settings_post("dispatch", {**post, "value": False})
    rig.county()
    rig.cad.settings_post("dispatch", {**post, "value": True})
    rig.at(100)
    rig.tick()
    assert rig.rigs() == []


def test_never_when_a_person_put_a_rig_on_first(rig):
    rig.county()
    rig.put_on(rig.iid(), "E60")
    rig.at(34)
    rig.paged()
    rig.at(100)
    rig.tick()
    assert rig.rigs() == ["E60"]


def test_a_newer_set_undone_leaves_the_older_call_as_it_is(rig):
    rig.person("R40", "OS")
    full(rig)
    rig.at(300)
    rig.county(eid="B1", location="88 Invented Avenue")
    rig.at(334)
    rig.paged("p9", PAGE.replace(ADDR, "88 Invented Avenue"), new=True)
    assert "E60" in rig.rigs("B1") and "E60" not in rig.rigs()
    assert len([t for t in rig.lines() if "reassigned" in t]) == 1
    older = rig.rigs()
    step = next(s for s in rig.inc("B1")["auto"]["steps"] if s["kind"] == "full")
    rig.cad.auto_undo(rig.iid("B1"), {"step": step["id"], "operator": "Lt. Test"})
    rig.tick()
    assert rig.rigs("B1") == [] and rig.rigs() == older
    assert len([t for t in rig.lines() if "reassigned" in t]) == 1


def test_mutual_aid_said_in_words_gets_nothing(rig):
    rig.county(comments=((T0, "mutual aid to a neighbouring department"),))
    rig.cad.update(rig.iid(), {"remarks": "Mutual aid requested", "operator": "JD"})
    rig.at(100)
    rig.tick()
    assert rig.rigs() == []


def test_a_fault_between_the_rigs_and_the_step_is_made_good(rig, monkeypatch):
    real = rig.cad.auto._step

    def boom(iid, kind, *a, **kw):
        if kind == "full":
            raise RuntimeError("failover")
        return real(iid, kind, *a, **kw)

    monkeypatch.setattr(rig.cad.auto, "_step", boom)
    full(rig)
    assert rig.rigs() == sorted(PC) and not rig.full_lines()
    assert all(rig.cad.store.unit(rig.uid(n))["assumed"] for n in PC)
    monkeypatch.setattr(rig.cad.auto, "_step", real)
    rig.tick()
    rig.tick()
    assert len(rig.full_lines()) == 1
    rig.cad.auto_undo(rig.iid(), {"step": rig.step("full")["id"], "operator": "Lt. Test"})
    assert rig.rigs() == []


def test_a_drill_gets_nothing(rig):
    rig.county(kind="DRILL")
    rig.at(100)
    rig.tick()
    assert rig.rigs() == []


def test_a_roles_tones_alone_are_no_full_department_page(rig):
    rig.county()
    rig.at(34)
    rig.monitor = IncidentStore({"Port Chester FD", "Port Chester · Fire"}, geocode=lambda d: None)
    rig.cad.monitor_names |= {"Port Chester · Fire"}   # the role's tones are ours too
    rig.paged(depts=CHIEFS)
    assert rig.cad.store.one("SELECT 1 AS x FROM auto_full_pages WHERE incident_id = ?", (rig.iid(),))   # it got there
    rig.at(100)
    rig.tick()
    assert rig.rigs() == []


def test_the_departments_tones_beside_a_roles_are(rig):
    rig.county()
    rig.paged(depts=("Port Chester FD", *CHIEFS))
    assert rig.rigs() == sorted(PC)


def test_a_sweep_before_the_pages_rigs_are_assigned_takes_nothing_off_them(rig, monkeypatch):
    rig.county()
    rig.at(100)
    rig.tick()
    real = rig.cad.auto.on_page

    def late(*a, **kw):
        rig.tick()                                               # the ticker, between the reading and the units
        real(*a, **kw)

    monkeypatch.setattr(rig.cad.auto, "on_page", late)
    rig.at(110)
    rig.paged("p1", PAGE_UNITS)
    assert rig.rigs() == ["E60", "L31"]
    assert not [t for t in rig.lines() if "taken off" in t and ("E60" in t.split(":")[-1])]


def test_a_fold_into_a_call_that_names_its_own_rigs_takes_the_set_off(rig):
    full(rig)
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue", units=("E64",))
    kept = rig.iid("B1")
    rig.at(70)
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("E64",), aliases=["A1"],
                 times={"dispatched": T0 + 60})
    rig.poll()
    rig.tick()
    assert sdept(rig, kept) == ["E64"]


def test_a_substitute_for_a_set_already_on_has_no_age_limit(rig):
    full(rig)
    rig.at(3000)
    rig.person("TL2", "OS")
    rig.tick()
    assert "L31" in rig.rigs()


def test_a_rig_a_person_took_off_the_kept_call_is_not_brought_back_by_a_fold(rig):
    full(rig)
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue", units=("DPT239",))
    kept = rig.iid("B1")
    rig.cad.auto.mark_units(kept, ["E60"], "Lt. Test")
    rig.at(70)
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("DPT239",), aliases=["A1"],
                 times={"dispatched": T0 + 60})
    rig.poll()
    rig.tick()
    assert sdept(rig, kept) == sorted(set(PC) - {"E60"}) and rig.status("E60") == "AV"


# -- the second review ---------------------------------------------------------------------------------------------


def _boom(*a, **kw):
    raise RuntimeError("full department broken")


@pytest.mark.parametrize("broken", ["hand_rigs", "first_rigs", "note_reports", "page_read", "sweep", "release"])
def test_a_fault_here_stops_no_page_county_update_close_or_person(rig, monkeypatch, broken):
    if broken == "hand_rigs":
        rig.cad.store.db.execute("DROP TABLE hand_rigs")
    else:
        monkeypatch.setattr(rig.cad.auto.full, broken, _boom)
    rig.county()
    iid = rig.iid()
    rig.at(34)
    rig.paged()
    assert rig.cad.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = 'paging'", (iid,))
    rig.at(60)
    rig.change_(location="414 Sample Road")
    assert rig.cad.store.incident(iid)["address"] .startswith("414 Sample")
    rig.person("E59", "DP", incident_id=iid)
    assert "E59" in rig.on_call()
    rig.person("E59", "AV")
    rig.at(600)
    rig.change_(times={"dispatched": T0, "in_service": T0 + 590})
    assert rig.cad.store.incident(iid)["status"] == "closed"


@pytest.mark.parametrize("broken", ["fold", "move_pages"])
def test_a_fault_in_a_merge_hook_never_stops_the_merge_or_the_feed(rig, monkeypatch, broken):
    full(rig)
    old = rig.iid()
    monkeypatch.setattr(rig.cad.auto.full, broken, _boom)
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue")
    kept = rig.iid("B1")
    rig.at(70)
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("DPT239",), aliases=["A1"],
                 times={"dispatched": T0 + 60})
    rig.poll()
    assert rig.cad.store.incident(old)["status"] == "closed"
    rig.change_("B1", location="90 Invented Avenue")
    assert rig.cad.store.incident(kept)["address"].startswith("90 Invented")
    rig.cad.scope.move(old, kept)


def test_a_set_taken_off_stays_off_when_the_county_event_carries_on_as_another(rig):
    full(rig)
    old = rig.iid()
    step = rig.step("full")
    rig.cad.auto_undo(old, {"step": step["id"], "operator": "Lt. Test"})
    rig.person("E59", "OS", incident_id=old)                    # worked: the merge keeps it
    rig.at(60)
    rig.county(eid="B1", location="88 Invented Avenue")
    rig.at(70)
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("DPT239",), aliases=["A1"],
                 times={"dispatched": T0 + 60})
    rig.poll()
    assert rig.cad.store.incident(old)["status"] != "closed"
    rig.at(200)
    rig.tick()
    assert rig.rigs("B1") == []


def test_the_announcement_repeated_as_another_page_still_narrows(rig):
    full(rig)
    rig.at(90)
    rig.paged("p2", PAGE_UNITS)
    rig.tick()
    assert rig.rigs() == ["E60", "L31"]


def test_mutual_aid_said_on_the_page_gets_nothing(rig):
    rig.county()
    rig.at(34)
    rig.paged(text=f"Port Chester Fire Department, respond mutual aid to a fire alarm, {ADDR}.")
    rig.at(100)
    rig.tick()
    assert rig.rigs() == []


def test_the_countys_first_minute_is_the_creation(rig):
    rig.county(units=())
    rig.at(30)
    rig.change_(units=("DPT239", "E60"))
    rig.at(40)
    rig.paged()
    rig.at(100)
    rig.tick()
    assert rig.rigs() == ["E60"]


def test_a_rig_listed_after_the_first_minute_signed_on(rig):
    rig.county(units=())
    rig.at(90)
    rig.change_(units=("DPT239", "E60"))
    rig.paged()
    rig.tick()
    assert rig.rigs() == sorted(PC)


def test_an_untyped_page_of_a_roles_tones_alone_gets_nothing_later_either(rig):
    rig.county()
    rig.at(34)
    rig.monitor = IncidentStore({"Port Chester FD", "Port Chester · Fire"}, geocode=lambda d: None)
    rig.cad.monitor_names |= {"Port Chester · Fire"}
    rig.paged(text=f"Call headquarters about {ADDR}.", depts=CHIEFS)
    assert rig.cad.store.one("SELECT 1 AS x FROM auto_full_pages WHERE incident_id = ?", (rig.iid(),))
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


def test_an_unmerged_page_takes_its_reading_with_it(rig):
    rig.paged(text="Port Chester Fire Department, Engine 60, Ladder 31, respond to a fire alarm, 7 Made Up Lane.")
    [card] = [i["id"] for i in rig.incidents()]
    rig.at(20)
    rig.county(location="400 Sample St")
    iid = rig.iid()
    assert iid != card
    rig.cad.sources.merge_page(card, iid, "Lt. Test")
    rig.tick()
    assert "E58" not in rig.rigs()
    rig.at(60)
    rig.cad.sources.unmerge_page(card, "Lt. Test")
    rig.at(200)
    rig.tick()
    assert "E58" in rig.rigs()


def test_two_towns_a_narrowed_departments_rigs_are_never_put_back(rig):
    iid = two_towns(rig, ("DPT239",), ("DPT266",))
    rig.at(120)
    rig.tick()
    assert sdept(rig, iid) == sorted([*PC, "L30"])
    rig.paged(text="Port Chester Fire Department, Engine 60, respond to a fire alarm, I 999 southbound mile marker 12.6.")
    assert sdept(rig, iid) == ["E60", "L30"]
    rig.at(300)                                                  # past the initial window
    rig.paged(text="Port Chester Fire Department, full department, respond to a fire alarm, I 999 southbound mile marker 12.6.")
    rig.at(400)
    rig.tick()
    assert sdept(rig, iid) == ["E60", "L30"]


def test_a_later_pages_tones_narrow_no_department(rig):
    iid = two_towns(rig, ("DPT239",), ("DPT266",))
    rig.paged(text="Port Chester Fire Department, Engine 60, respond to a fire alarm, I 999 southbound mile marker 12.6.")
    rig.at(130)
    rig.tick()
    assert "L30" in sdept(rig, iid)
    rig.at(200)
    rig.paged("p2", "Rye Brook Fire Department, Engine 14, respond to a fire alarm, I 999 southbound mile marker 12.6.",
              depts=("Rye Brook FD",))
    rig.tick()
    assert "L30" in sdept(rig, iid)


def test_the_lesser_feeds_first_version_never_decides_over_the_ruling_feeds(tmp_path):
    rig = R(tmp_path, FakeFeed("county", "County feed", rank=1), FakeFeed("mirror", "Mirror feed", rank=2))
    county, mirror = rig.feeds
    mirror.put("M1", type="ALARM/COMM", location=ADDR, units=("DPT239", "E60"), times={"dispatched": T0})
    rig.poll()
    rig.at(20)
    county.put("A1", type="ALARM/COMM", location=ADDR, units=("DPT239",), times={"dispatched": T0})
    rig.poll()
    assert len(rig.incidents()) == 1
    rig.at(34)
    rig.paged()
    rig.tick()
    assert set(PC) <= set(rig.rigs())


def test_the_sweeps_cost(rig):
    for n in range(10):
        rig.county(eid=f"A{n}", location=f"{100 + n} Sample Road")
    rig.at(100)
    rig.tick()
    rig.tick()                                                   # (the look after its own writes)
    seen: list[str] = []
    rig.cad.store.db.set_trace_callback(lambda q: seen.append(q) if q.lstrip()[:6].upper() in ("SELECT", "WITH a") else None)
    rig.tick()
    assert seen == []                                            # nothing changed: no query at all
    rig.cad.store.rev += 1                                       # something did: one look at everything
    rig.tick()
    rig.cad.store.db.set_trace_callback(None)
    assert len(seen) < 60, len(seen)


# -- the initial window: the latest reading decides -----------------------------------------------------------------

PAGE_ONE_UNIT = f"Port Chester Fire Department, Engine 60, respond to a fire alarm, {ADDR}."


@pytest.mark.parametrize("removed", [False, True])
def test_within_the_window_the_latest_reading_decides_both_ways(rig, removed):
    full(rig)
    assert rig.rigs() == sorted(PC)
    rig.at(40)
    rig.paged(text=PAGE_ONE_UNIT)
    assert rig.rigs() == ["E60"]
    if removed:                                              # a person takes one back off what a page put on
        rig.person("E60", "AV")
    rig.at(48)
    rig.paged()
    rig.tick()
    rig.tick()
    assert rig.rigs() == sorted(set(PC) - ({"E60"} if removed else set()))
    lines = [t for t in rig.lines() if t.startswith("Full department:") or "taken off" in t]
    assert [t.split(":")[0] for t in lines] == ["Full department", "Page", "Full department"]
    assert len(rig.on_call()) == len(set(rig.on_call()))


def test_after_the_window_only_a_page_saying_full_department_puts_it_back(rig):
    full(rig)
    rig.at(40)
    rig.paged(text=PAGE_ONE_UNIT)
    rig.at(170)
    rig.paged()                                              # the first page read again, late
    rig.paged("p2", PAGE)                                    # a later full department page, not saying it
    rig.tick()
    assert rig.rigs() == ["E60"]
    rig.at(220)
    rig.paged("p3", PAGE_SAID)
    rig.tick()
    assert rig.rigs() == sorted(PC)


def test_a_repeat_within_the_window_puts_a_narrowed_set_back(rig):
    rig.county()
    rig.at(34)
    rig.paged(text=PAGE_ONE_UNIT)
    assert rig.rigs() == ["E60"]
    rig.at(90)
    rig.paged("p2", PAGE_SAID)
    rig.tick()
    assert rig.rigs() == sorted(PC)


# -- the words name the department; another town's fire ------------------------------------------------------------

RB = ("Rye Brook FD",)


def toned(rig, text, depts=RB, location=ADDR):
    rig.county(location=location)
    rig.at(34)
    rig.paged(text=text, depts=depts)
    rig.tick()


@pytest.mark.parametrize("text", [f"Port Chester, full department response, {ADDR}.",
                                  f"Port Chester Fire Department, full department, respond to a fire alarm, {ADDR}."])
def test_full_department_said_of_us_counts_whatever_the_tones(rig, text):
    toned(rig, text)
    assert set(PC) <= set(rig.rigs())


def test_a_department_only_mentioned_is_not_paged(rig):
    toned(rig, f"Rye Brook Fire Department, full department, respond to a fire alarm, {ADDR}, near the Port Chester line.")
    assert rig.rigs() == ["L30"]


OTHERS = ("Port Chester FD", "Rye Brook FD")


def test_another_towns_fire_gets_no_set_and_no_fallback(rig):
    toned(rig, f"Rye, full response. Rye Brook, one engine. Larchmont, one engine, {ADDR}.", depts=OTHERS)
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


def test_the_set_already_on_comes_off_when_the_page_is_another_towns_fire(rig):
    rig.county()
    rig.at(100)
    rig.tick()
    assert rig.rigs() == sorted(PC)
    rig.paged(text=f"Rye, full response. Port Chester, one engine, {ADDR}.")
    rig.tick()
    assert rig.rigs() == []


@pytest.mark.parametrize("text", [f"Port Chester Fire Department, respond to a fire alarm, {ADDR}, a rescue from Purchase.",
                                  f"Port Chester Fire Department, full department, a ladder from Rye, {ADDR}."])
def test_mutual_aid_toned_with_us_on_our_own_call_changes_nothing(rig, text):
    toned(rig, text, depts=("Port Chester FD", "Purchase FD"))
    assert set(PC) - {"TL2"} <= set(rig.rigs())


@pytest.mark.parametrize("location", ["412 Sample Road, Larchmont", "I-999 SB MM 12.6 GREENWICH"])
def test_a_call_in_another_town_gets_no_set(rig, location):
    toned(rig, f"Port Chester Fire Department, respond to a fire alarm, {location}.", depts=("Port Chester FD",),
          location=location)
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


@pytest.mark.parametrize("location", ["5 Harrison Ave", "100 Rye Road", "412 Sample Road, Port Chester", "940 King St, Rye Brook"])
def test_our_towns_and_streets_named_for_others_still_get_it(rig, location):
    toned(rig, f"Port Chester Fire Department, respond to a fire alarm, {location}.", depts=("Port Chester FD",),
          location=location)
    assert set(PC) <= set(rig.rigs())


# -- as speech-to-text writes it; a department we don't list -------------------------------------------------------


@pytest.mark.parametrize("text", [
    f"0 Rye a full response. Ryebrook one Engine. Largemont one Engine, {ADDR}, the Example Lodge.",
    f"Rye for just a full response. Rybrook one engine, {ADDR}.",
    f"Rye just a full response. Ry Brook, a ladder, {ADDR}."])
def test_another_towns_full_response_as_it_is_heard(rig, text):
    toned(rig, text, depts=("Rye FD", "Rye Brook FD"))
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


@pytest.mark.parametrize("name", ["Portchester", "Porchester", "Por Chester", "Fort Chester", "Fortchester",
                                  "Forchester"])
def test_port_chester_as_it_is_heard(rig, name):
    toned(rig, f"{name} for a full department response, {ADDR}.")
    assert set(PC) <= set(rig.rigs())


def test_4_chester_right_before_full_is_port_chester(rig):
    toned(rig, f"4 Chester full department response, {ADDR}.")
    assert set(PC) <= set(rig.rigs())


def test_a_house_number_before_chester_is_no_department():
    from sizeup.cad.fulldept import said_of
    ours = {"port chester", "rye brook"}
    assert said_of("respond to 4 Chester Road, full department", ours, {"rye"}) == (set(), False)
    assert said_of("Ryebrook a full response", ours, {"rye"}) == ({"rye brook"}, False)
    assert said_of("Rye Brook, just a full response", ours, {"rye"}) == ({"rye brook"}, False)


@pytest.mark.parametrize("units", [("DPT9999",), ("DPT9999B",)])
def test_a_placeholder_of_a_department_we_dont_list_is_not_ours(rig, units):
    rig.county(units=units)
    rig.at(200)
    rig.tick()
    assert rig.rigs() == []


# -- in doubt the set goes on ----------------------------------------------------------------------------------------

FIRES = ["a truck fire", "a truck accident", "an engine fire in a vehicle"]


@pytest.mark.parametrize("what", FIRES)
@pytest.mark.parametrize("tail", ["", ", full department response"])
def test_a_truck_or_an_engine_on_fire_asks_no_one_for_a_rig(rig, what, tail):
    toned(rig, f"Port Chester Fire Department, respond, {what}, {ADDR}{tail}.", depts=("Port Chester FD",))
    assert set(PC) <= set(rig.rigs())


@pytest.mark.parametrize("when", [("p1", 20), ("p2", 20), ("p2", 146), ("p2", 300)])
@pytest.mark.parametrize("what", FIRES)
def test_a_truck_fire_said_again_takes_no_set_off(rig, when, what):
    full(rig)
    pid, dt = when
    rig.at(34 + dt)
    rig.paged(pid, f"Port Chester, {what}, {ADDR}.")
    rig.tick()
    assert rig.rigs() == sorted(PC)


@pytest.mark.parametrize("what", FIRES)
def test_a_truck_fire_paged_after_the_fallback_keeps_the_set(rig, what):
    rig.county()
    rig.at(100)
    rig.tick()
    rig.paged(text=f"Port Chester, {what}, {ADDR}.")
    rig.tick()
    assert rig.rigs() == sorted(PC)


@pytest.mark.parametrize("words", [
    f"{ADDR} Riverside, full department response", f"{ADDR} at the Byram, full department response",
    f"{ADDR}, in Rye, full department response", f"{ADDR}. Riverside, full department response",
    f"{ADDR}, respond to the Harrison, full department"])
def test_a_place_before_the_full_wording_is_not_another_town(rig, words):
    toned(rig, f"Port Chester Fire Department, respond to a fire alarm, {words}.", depts=("Port Chester FD",))
    for card in [i["id"] for i in rig.incidents() if i["status"] == "queued"]:
        rig.cad.sources.merge_page(card, rig.iid(), "Lt. Test")      # (matching puts a town's name on its own card)
        rig.tick()
    assert set(PC) <= set(rig.rigs()), rig.lines()


@pytest.mark.parametrize("location", ["412 Sample Road @ RIVERSIDE", "412 Sample Road & Purchase",
                                      "412 Sample Road and Purchase", "412 Sample Road / Byram",
                                      "412 Sample Road : PURCHASE", "412 Sample Road near Purchase",
                                      "412 Sample Road x Purchase", "412 Sample Road - Purchase",
                                      "412 Sample Rd (Riverside)"])
def test_a_cross_street_or_bracketed_place_is_not_the_town(rig, location):
    toned(rig, f"Port Chester Fire Department, respond to a fire alarm, {location}.", depts=("Port Chester FD",),
          location=location)
    rig.at(200)
    rig.tick()
    assert set(PC) <= set(rig.rigs())


def test_the_words_of_a_long_page_are_read_in_bounded_time():
    from sizeup.cad.fulldept import said_of
    ours, others = {"port chester", "rye brook"}, {"rye", "larchmont", "harrison"}
    for shape in ("rye full ", "port chester ", "port chester full ", "1 . ", "rye, "):
        text = (shape * 16000)[:16000]
        start = time.perf_counter()
        said_of(text, ours, others)
        assert time.perf_counter() - start < 0.5, shape


def test_page_rows_from_an_earlier_commit_are_read(rig):
    full(rig)
    old = {"heard": T0, "kind": "full", "full": ["port chester"], "said": False, "named": [],
           "covered": ["port chester"], "role": [], "mutual": False}
    got = rig.cad.auto.full._agg([old, {**old, "heard": T0 + 500}])
    assert got["full"] == {"port chester": False} and got["other"] is False


_PC = ["a fire alarm", "a smoke alarm", "a commercial fire alarm", "a gas leak", "an odor of gas", "a carbon monoxide alarm",
       "a CO alarm", "a water condition", "a water rescue", "an elevator rescue", "a technical rescue", "a brush fire",
       "a mulch fire", "a vehicle fire", "a car fire", "a truck fire", "an engine fire in a vehicle", "a truck accident",
       "a structure fire", "a chimney fire"]
_STREETS = ["12 Rye Road", "40 Purchase Street", "5 Harrison Avenue", "20 Greenwich Avenue", "8 Larchmont Place",
            "30 Riverside Avenue", "15 Byram Road", "22 Mamaroneck Avenue", "412 Sample Road", "9 Glenville Street"]
_SWEEP = [(dept, f"{lead}{what}{tail}", _STREETS[n % len(_STREETS)])
          for dept, lead, tail in (("Port Chester", "Port Chester Fire Department, respond to ", ""),
                                   ("Rye Brook", "Rye Brook Fire Department, full department, respond to ", ""))
          for n, what in enumerate(_PC)]


@pytest.mark.parametrize("dept,words,street", _SWEEP)
def test_ordinary_full_department_pages_get_their_set(rig, dept, words, street):
    pc = dept == "Port Chester"
    rig.county(location=street, units=("DPT239",) if pc else ("DPT266",))
    rig.at(34)
    rig.paged(text=f"{words}, {street}.", depts=(f"{dept} FD",))
    rig.tick()
    assert (set(PC) <= set(rig.rigs())) if pc else rig.rigs() == ["L30"], (rig.rigs(), rig.lines())


@pytest.mark.parametrize("text", [f"Rye, full department response, respond to a fire alarm, {ADDR}.",
                                  f"Fire Department. Rye, full response, {ADDR}."])
def test_rye_with_only_rye_brooks_tones_is_rye_brook(rig, text):
    toned(rig, text)                                              # "Brook" lost: Rye's own tones were not heard
    assert rig.rigs() == ["L30"]
    toned_again = f"Rye, full response, {ADDR}."
    rig.at(60)
    rig.paged("p1", toned_again, depts=RB)
    rig.tick()
    assert rig.rigs() == ["L30"]


# -- a person's dispatch between the rule's pick and its write ------------------------------------------------------


def _meanwhile(rig, monkeypatch, act, takes):
    """act() runs once, after the rule has picked a rig named takes and before its write."""
    real = rig.cad.store.assign
    done = []

    def assign(iid, unit_ids, *a, **kw):
        if kw.get("rule") and not done and rig.uid(takes) in unit_ids:
            done.append(True)
            with monkeypatch.context() as m:           # (a person's thread waits for the lock: its sweep comes after)
                m.setattr(rig.cad.auto, "sweep", lambda: None)
                act()
        return real(iid, unit_ids, *a, **kw)

    monkeypatch.setattr(rig.cad.store, "assign", assign)
    return done


def _other_call(rig):
    rig.county(eid="Z9", location="9 Other Lane", units=("U65",))
    return rig.iid("Z9")


@pytest.mark.parametrize("name,instead", [("E60", None), ("R40", "R41"), ("TL2", "L31")])
def test_a_rig_a_person_just_dispatched_is_not_taken(rig, monkeypatch, name, instead):
    other = _other_call(rig)
    done = _meanwhile(rig, monkeypatch, lambda: rig.person(name, "DP", incident_id=other), name)
    full(rig)
    assert done and name in rig.on_call("Z9") and name not in rig.on_call()
    assert not any("reassigned" in t for t in rig.lines("Z9"))
    [line] = rig.full_lines()
    assert name not in line.replace(",", " ").split()
    if instead:
        assert instead in rig.rigs() and instead in line


@pytest.mark.parametrize("status", ["OS", "UNMANNED", "OL"])
def test_a_rig_whose_status_changed_meanwhile_is_not_taken(rig, monkeypatch, status):
    done = _meanwhile(rig, monkeypatch, lambda: rig.person("E60", status), "E60")
    full(rig)
    assert done and "E60" not in rig.rigs() and rig.status("E60") == status
    assert not any("E60" in t for t in rig.full_lines())


def test_a_rig_a_person_put_on_and_took_off_meanwhile_stays_off(rig, monkeypatch):
    def act():
        rig.person("E60", "DP", incident_id=rig.iid())
        rig.person("E60", "AV")

    done = _meanwhile(rig, monkeypatch, act, "E60")
    full(rig)
    assert done and "E60" not in rig.rigs()


@pytest.mark.parametrize("out,sub", [("E58", "E59"), ("R40", "R41")])
def test_the_spare_and_the_substitute_are_not_taken_from_a_person(rig, monkeypatch, out, sub):
    full(rig)
    other = _other_call(rig)
    done = _meanwhile(rig, monkeypatch, lambda: rig.person(sub, "DP", incident_id=other), sub)
    rig.person(out, "OS")
    rig.tick()
    rig.tick()
    assert done and sub in rig.on_call("Z9") and sub not in rig.on_call()
    assert not any(t.endswith(f"{sub} dispatched") for t in rig.lines())


def test_a_removal_never_clears_a_rig_that_moved_meanwhile(rig, monkeypatch):
    full(rig)
    other = _other_call(rig)
    real = rig.cad.store.full_off
    done = []

    def off(iid, uid, *a, **kw):
        if uid == rig.uid("E62") and not done:
            done.append(True)
            with monkeypatch.context() as m:
                m.setattr(rig.cad.auto, "sweep", lambda: None)
                rig.person("E62", "DP", incident_id=other)
        return real(iid, uid, *a, **kw)

    monkeypatch.setattr(rig.cad.store, "full_off", off)
    rig.at(40)
    rig.paged(text=PAGE_ONE_UNIT)
    assert done and "E62" in rig.on_call("Z9")
    assert not any("E62" in t for t in rig.lines() if "taken off" in t)


def test_an_unmoved_rig_taken_off_keeps_the_time_its_status_began(rig):
    rig.person("E60", "AV")
    since = rig.cad.store.unit(rig.uid("E60"))["status_at"]
    rig.at(50)
    rig.county()
    rig.at(84)
    rig.paged()
    rig.at(90)
    rig.paged(text=f"Port Chester Fire Department, Engine 62, respond to a fire alarm, {ADDR}.")
    u = rig.cad.store.unit(rig.uid("E60"))
    assert u["incident_id"] is None and u["status_at"] == since


def test_reading_the_units_stays_flat_as_old_rows_pile_up(rig):
    full(rig)
    seen: list[str] = []
    rig.cad.store.db.set_trace_callback(seen.append)
    rig.cad.store.units()
    rig.cad.store.db.set_trace_callback(None)
    plans = [r[3] for q in seen if "full_rigs" in q
             for r in rig.cad.store.db.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
    assert plans and not [p for p in plans if re.search(r"LIST SUBQUERY|SCAN (f|full_rigs)\b", p)], plans


def test_a_call_a_person_just_closed_gets_no_rigs(rig, monkeypatch):
    done = _meanwhile(rig, monkeypatch, lambda: rig.cad.store.close(rig.iid(), "COMPLETE", "Lt. Test"), "E60")
    full(rig)
    rig.at(200)
    rig.tick()
    assert done and rig.cad.store.incident(rig.iid())["status"] == "closed"
    assert rig.rigs() == [] and rig.full_lines() == [] and {rig.status(n) for n in PC} == {"AV"}


def test_a_merge_taking_a_rig_off_keeps_the_time_its_status_began(rig):
    rig.county(eid="B1", location="88 Invented Avenue", units=("U65",))
    kept = rig.iid("B1")
    rig.person("E60", "DP", incident_id=kept)
    rig.person("E60", "AV")                                      # a person's: off that call for good
    since = rig.cad.store.unit(rig.uid("E60"))["status_at"]
    rig.at(20)
    full(rig)
    assert "E60" in rig.rigs()
    rig.at(80)
    rig.feed.put("B1", type="ALARM/COMM", location="88 Invented Avenue", units=("U65",), aliases=["A1"],
                 times={"dispatched": T0})
    rig.poll()
    u = rig.cad.store.unit(rig.uid("E60"))
    assert any("a person took it off before" in t for t in rig.lines("B1"))
    assert u["incident_id"] is None and u["status_at"] == since
