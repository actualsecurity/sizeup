"""#1385, automatic release and close, and the review of the early accept. Invented data only."""

from __future__ import annotations

import pytest

from sizeup.cad.automode import AutoDispatch
from sizeup.cad.mareturn import said_returned
from sizeup.cad.store import CadError
from tests.test_early_accept import accept_first, county, on_call, release, restart
from tests.test_full_department import PC, R, sdept, two_towns
from tests.test_incident_sources import T0

pytestmark = pytest.mark.hand_dispatch_gate
MA = "RETURN ALL MA COMPANIES"


@pytest.fixture
def rig(tmp_path):
    return R(tmp_path)


# -- the review of the early accept ---------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["a report lands between", "the hub dies between"])
def test_an_accept_that_coincides_with_the_first_report_is_tracked(rig, monkeypatch, how):
    iid = accept_first(rig, accept=False)
    after = rig.cad.auto.accepted
    if how == "a report lands between":
        def between(i):
            county(rig)
            after(i)
        monkeypatch.setattr(rig.cad.auto, "accepted", between)
    else:
        monkeypatch.setattr(rig.cad.auto, "accepted", lambda i: None)    # never reached
    rig.at(60)
    rig.cad.accept(iid, {"type": "STRU", "operator": "Lt. Test"})
    if how == "the hub dies between":
        restart(rig)
        county(rig)
    assert inc_auto(rig, iid)["tracked"] and on_call(rig, iid) == ["2393", "R40"]


def inc_auto(rig, iid):
    return rig.cad.full(iid)["auto"]


def on_scene(rig, iid=None, units=("R40", "2393"), kind="MA/FIRE"):
    """A tracked call with the county's rigs on location."""
    iid = iid or accept_first(rig)
    county(rig, units=units, kind=kind)
    rig.at(200)
    rig.change_(unit_times={u: {"on_location": T0 + 190} for u in units})
    return iid


def test_retyped_as_our_call_nothing_is_released_or_closed_as_mutual_aid(rig):
    iid = on_scene(rig)
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    p = release(rig, iid)
    assert p["units"]
    rig.at(320)
    rig.change_(type="ALARM/COMM")
    assert release(rig, iid) is None
    with pytest.raises(CadError):
        rig.cad.ma_return(iid, {"step": p["id"], "release": True, "operator": "Lt. Test"})
    rig.at(330)
    rig.change_(comments=((T0 + 290, MA), (T0 + 325, "MA CO'S RETURNED")))
    assert on_call(rig, iid) == ["2393", "R40"]
    for name in ("R40", "2393"):
        rig.cad.unit_status(rig.uid(name), {"status": "AV", "operator": "Lt. Test"})
    rig.at(330 + 121)
    rig.tick()
    assert rig.cad.store.incident(iid)["status"] in ("pending", "active")


def split(rig, first=("E60",), second=("L30",)):
    iid = two_towns(rig, first, second)
    return iid


def test_one_towns_run_retyped_mutual_aid_blocks_only_that_towns_set(rig):
    iid = two_towns(rig, ("DPT239",), ("DPT266",))
    rig.at(40)
    rig.change_("C2", type="MA/FIRE")
    rig.at(130)
    rig.tick()
    assert sdept(rig, iid) == sorted(PC)


def test_a_second_feeds_mutual_aid_does_not_block_the_set(rig):
    from tests.test_dispatch_modes_review import _two_feeds
    mirror = _two_feeds(rig)
    rig.county(units=("DPT239",))
    rig.at(10)
    mirror.put("M1", type="MA/FIRE", location="412 Sample Road", units=("DPT239",), times={"dispatched": T0})
    rig.poll()
    rig.at(100)
    rig.tick()
    assert [n for n in rig.on_call() if not n.startswith("DPT")] == sorted(PC)


def test_only_the_mutual_aid_runs_rigs_are_offered(rig):
    iid = two_towns(rig, ("E60",), ("L30",))
    rig.at(100)
    rig.change_("C1", unit_times={"E60": {"on_location": T0 + 90}})
    rig.change_("C2", type="MA/FIRE", unit_times={"L30": {"on_location": T0 + 90}})
    rig.at(200)
    rig.change_("C2", comments=((T0 + 190, MA),))
    assert release(rig, iid)["units"] == ["L30"]
    assert {"E60", "L30"} <= set(on_call(rig, iid))


def test_words_older_than_a_rig_never_touch_it(rig):
    iid = accept_first(rig)
    county(rig, units=("R40",))
    rig.at(600)
    rig.change_(units=("R40", "2393"), comments=((T0 + 290, MA),))
    assert "2393" in on_call(rig, iid)
    assert release(rig, iid) is None or "2393" not in release(rig, iid)["units"]


@pytest.mark.parametrize("text", [
    "ALL MUTUAL AID UNITS IN SERVICE AT YOUR HEADQUARTERS", "MA COMPANIES ARE IN SERVICE AND RESPONDING",
    "MA UNITS GOING IN SERVICE ON SCENE", "RETURNING ALL MA COMPANIES TO THE SCENE",
    "ALL MA COMPANIES RETURNED - E12 REMAINING"])
def test_words_that_keep_or_place_anyone_are_no_order_back(text):
    assert not said_returned(text)


@pytest.mark.parametrize("body", [{}, {"release": None}, {"release": "no"}])
def test_an_answer_without_release_is_refused(rig, body):
    iid = on_scene(rig)
    rig.change_(comments=((T0 + 195, MA),))
    p = release(rig, iid)
    with pytest.raises(CadError):
        rig.cad.ma_return(iid, {"step": p["id"], "operator": "Lt. Test", **body})
    assert release(rig, iid)


def test_a_rig_a_person_put_back_is_off_the_offer(rig):
    iid = on_scene(rig)
    rig.at(300)
    rig.change_(comments=((T0 + 290, MA),))
    rig.at(320)
    rig.cad.unit_status(rig.uid("R40"), {"status": "AV", "operator": "Lt. Test"})
    rig.at(330)
    row = next(a for a in rig.cad.full(iid)["assignments"] if a["name"] == "R40")
    rig.cad.return_unit(iid, {"unit_id": row["unit_id"], "status": "OL", "operator": "Lt. Test"})
    assert release(rig, iid)["units"] == ["2393"]
