"""#1385: a 60 Control page a person accepted before the county feed's first report is still moved through the call by
automation, the full department rule never acts on a county mutual aid call, and "Mutual aid returned: release?".
Synthetic only: a scripted feed, made-up pages, places and words."""

from __future__ import annotations

import json

import pytest

from sizeup.cad.automode import AutoDispatch
from sizeup.cad.mareturn import said_returned
from sizeup.cad.store import CadError
from tests.test_full_department import PAGE, PAGE_SAID, PC, R
from tests.test_incident_sources import T0

pytestmark = pytest.mark.hand_dispatch_gate
OURS = ("R40", "2393")
OTHERS = ("E9901", "DPT239")


@pytest.fixture
def rig(tmp_path):
    return R(tmp_path)


def restart(rig):
    """The hub restarted: stored state only."""
    rig.cad.auto = AutoDispatch(rig.cad, clock=rig.clock, log=lambda m: None)


def accept_first(rig, text=PAGE, accept=True):
    rig.at(0)
    iid = rig.paged(text=text)
    iid = iid if isinstance(iid, int) else rig.cad.store.one("SELECT MAX(id) AS i FROM incidents")["i"]
    rig.at(40)
    rig.cad.update(iid, {"address": "412 Sample Road", "operator": "Lt. Test"})
    if accept:
        rig.at(60)
        rig.cad.accept(iid, {"type": "STRU", "operator": "Lt. Test"})
    return iid


def county(rig, at=70, kind="MA/FIRE", units=OURS, **kw):
    rig.at(at)
    rig.county(units=units, kind=kind, location="412 Sample Road", **kw)


def inc(rig, iid):
    return rig.cad.full(iid)


def on_call(rig, iid):
    return sorted(a["name"] for a in inc(rig, iid)["assignments"] if not a["cleared_at"])


def release(rig, iid):
    return inc(rig, iid)["auto"]["release_pending"]


@pytest.mark.parametrize("order", ["person first", "feed first"])
def test_the_whole_call(rig, order):
    """Page, person, county, comment, one click; a restart between each."""
    if order == "person first":
        iid = accept_first(rig)
        restart(rig)
        county(rig)
    else:
        iid = accept_first(rig, accept=False)
        restart(rig)
        county(rig, at=45)
        rig.at(60)                                                  # accepted by the feed: the person sets the type
        assert rig.cad.store.incident(iid)["status"] != "queued"
        rig.cad.update(iid, {"type": "STRU", "subtype": "", "operator": "Lt. Test"})
    assert rig.iid() == iid
    got = inc(rig, iid)
    assert got["auto"]["tracked"] and got["type"] == "STRU" and got["address"].startswith("412 Sample")
    assert on_call(rig, iid) == ["2393", "R40"]                     # the county's rigs only: no full department
    assert rig.status("R40") == rig.cad.lists.status_for("dispatched")

    restart(rig)                                                    # the person's "Add unit", a second later
    rig.at(72)
    rig.cad.attach(iid, {"unit_ids": [rig.uid("R40")], "status": "RS", "operator": "Lt. Test"})
    assert on_call(rig, iid) == ["2393", "R40"] and rig.status("R40") == "RS"
    assert len([a for a in inc(rig, iid)["assignments"] if a["name"] == "R40"]) == 1

    rig.at(300)
    rig.change_(unit_times={"2393": {"on_location": T0 + 290}})
    assert rig.status("2393") == "OL"
    assert release(rig, iid) is None
    restart(rig)
    rig.at(900)
    rig.change_(comments=((T0 + 890, "RETURN ALL MA COMPANIES"),))
    p = release(rig, iid)
    assert p["units"] == ["2393"] and p["text"] == "Mutual aid returned: release 2393?"
    assert on_call(rig, iid) == ["2393"]                            # R40, not there yet, by itself; 2393 on location: asked
    restart(rig)
    out = rig.cad.ma_return(iid, {"step": p["id"], "release": True, "operator": "Lt. Test"})
    assert out["released"] == ["2393"] and on_call(rig, iid) == []
    assert rig.status("R40") == "AV" and release(rig, iid) is None
    assert rig.cad.store.incident(iid)["status"] != "closed"        # (2 minutes later by itself: test_auto_release.py)
    rig.at(960)
    rig.change_(comments=((T0 + 890, "RETURN ALL MA COMPANIES"), (T0 + 950, "MA CO'S RETURNED")))
    assert release(rig, iid) is None and on_call(rig, iid) == []
    rig.at(1000)
    rig.change_(times={"dispatched": T0 + 70, "in_service": T0 + 990})
    assert rig.cad.store.incident(iid)["status"] == "closed"


def test_dismissed_is_never_asked_again(rig):
    iid = accept_first(rig)
    county(rig)
    rig.at(100)
    rig.change_(unit_times={u: {"on_location": T0 + 75} for u in OURS}, comments=((T0 + 80, "MA CO'S RETURNED"),))
    p = release(rig, iid)
    rig.cad.ma_return(iid, {"step": p["id"], "release": False, "operator": "Lt. Test"})
    restart(rig)
    rig.at(500)
    rig.change_(comments=((T0 + 80, "MA CO'S RETURNED"), (T0 + 490, "RETURN ALL MA COMPANIES")))
    assert release(rig, iid) is None and on_call(rig, iid) == ["2393", "R40"]
    with pytest.raises(CadError):
        rig.cad.ma_return(iid, {"step": p["id"], "release": True, "operator": "Lt. Test"})


def test_60_control_on_the_radio_offers_it_and_a_rig_returning_leaves_the_list(rig):
    iid = accept_first(rig)
    county(rig)
    rig.at(100)
    rig.change_(unit_times={u: {"on_location": T0 + 90} for u in OURS})
    rig.radio("307-r-call_r-t0", T0 + 500, "Rescue 40 returning", rig="R40", unit="R40")
    assert on_call(rig, iid) == ["2393"]
    rig.radio("307-m-call_m-t0", T0 + 600, SAID, unit="60 CTRL",
              radio_id="9999001")
    rig.cad.store.db.execute("UPDATE radio_traffic SET dispatcher = 1 WHERE id = '307-m-call_m-t0'")
    rig.cad.auto.on_radio_text("307-m-call_m-t0")
    assert release(rig, iid)["units"] == ["2393"]
    rig.radio("307-n-call_n-t0", T0 + 650, "2393 returning", rig="2393", unit="2393")
    assert release(rig, iid) is None


def test_our_own_call_with_other_departments_is_never_offered(rig):
    rig.county(kind="ALARM/COMM", units=("R40", "E9901"))
    rig.at(60)
    rig.change_(comments=((T0 + 50, "RETURN ALL MA COMPANIES"),))
    assert rig.inc()["auto"]["release_pending"] is None


# as speech-to-text punctuates 60 Control turning them back (invented words)
SAID = ("Okay, small fire on the exterior, about 50 feet from the structure. Knocked down by staff. You're going to "
        "stretch and handle with Example units. All mutual aid companies respond to Sample Avenue. Go back in service. "
        "All mutual aid companies respond to Sample Avenue. Go back in service.")


@pytest.mark.parametrize("text,yes", [
    ("RETURN ALL MA COMPANIES", True), ("MA CO'S RETURNED", True), ("ALL MUTUAL AID COMPANIES GOING BACK IN SERVICE", True),
    ("All mutual aid units, you can go back in service.", True), ("1412 ALL M/A COMPANIES RETURNED", True),
    ("DO NOT RETURN MA COMPANIES", False), ("HOLD ALL MA COMPANIES", False), ("2 MA COMPANIES RETURNED", False),
    ("ONE OF THE MA COMPANIES RETURNED", False), ("REQUEST MA COMPANIES", False), ("MA COMPANIES RETURNED TO SCENE", False),
    ("Have the mutual aid companies returned?", False), ("MA COMPANIES WILL BE RETURNED", False),
    ("MA COMPANIES RESPONDING", False), ("MA COMPANY IN SERVICE", False),
    (SAID, True),
    *[(f"All mutual aid companies {v} Sample Avenue{sep} Go back in service.", True)
      for v in ("respond to", "responding to", "en route to", "staged on") for sep in (".", ",", "")],
    ("All mutual aid companies responding to Example, stage on Sample Avenue.", False),
    ("All mutual aid companies respond to Sample Avenue. Engine 999, go back in service.", False),
    ("All mutual aid companies respond to Sample Avenue Engine 999 go back in service.", False),
    ("All mutual aid companies responding to Sample Avenue. Do not go back in service.", False),
    ("All mutual aid companies responding to Sample Avenue. Go back in service except Rescue 999.", False),
    ("All mutual aid companies responding to Sample Avenue, hold. Go back in service.", False),
    ("Hold all mutual aid companies responding to Sample Avenue. Go back in service.", False),
    ("All mutual aid companies except one responding to Sample Avenue. Go back in service.", False),
    ("Some mutual aid companies responding to Sample Avenue. Go back in service.", False),
    ("All mutual aid companies responding to Sample Avenue. Go back in service, only some.", False)])
def test_the_words(text, yes):
    assert bool(said_returned(text)) is yes


@pytest.mark.parametrize("text", [PAGE, PAGE_SAID])
def test_a_person_typing_structure_fire_never_gets_the_set_on_county_mutual_aid(rig, text):
    iid = accept_first(rig, text=text)
    county(rig, units=("DPT239",))
    assert inc(rig, iid)["auto"]["tracked"]
    rig.at(300)
    rig.tick()
    assert [n for n in on_call(rig, iid) if not n.startswith("DPT")] == []


def test_the_full_department_reaches_an_early_accepted_call(rig):
    iid = accept_first(rig)
    county(rig, kind="ALARM/COMM", units=("DPT239",))
    rig.at(200)
    rig.tick()
    assert [n for n in on_call(rig, iid) if not n.startswith("DPT")] == sorted(PC)


def test_what_a_person_did_first_is_left_alone(rig):
    iid = accept_first(rig)
    rig.cad.attach(iid, {"unit_ids": [rig.uid("R40")], "status": "OL", "operator": "Lt. Test"})
    rig.cad.attach(iid, {"unit_ids": [rig.uid("E60")], "status": "RS", "operator": "Lt. Test"})
    rig.cad.unit_status(rig.uid("E60"), {"status": "AV", "operator": "Lt. Test"})
    county(rig, units=("R40", "E60", "2393"), unit_times={"R40": {"responding": T0 + 65}})
    assert on_call(rig, iid) == ["2393", "R40"] and rig.status("R40") == "OL" and rig.status("E60") == "AV"
    assert len([a for a in inc(rig, iid)["assignments"] if a["name"] == "R40"]) == 1


def test_add_unit_long_after_still_says_already_on(rig):
    iid = accept_first(rig)
    county(rig)
    rig.at(400)
    with pytest.raises(CadError, match="Already on this event"):
        rig.cad.attach(iid, {"unit_ids": [rig.uid("R40")], "status": "RS", "operator": "Lt. Test"})


@pytest.mark.parametrize("why", ["pcfd", "pcfd and back", "typed", "before this code", "closed report", "old report",
                                 "possibly", "closed by hand"])
def test_stays_manual(rig, why):
    if why == "typed":
        rig.at(0)
        iid = rig.cad.create({"type": "STRU", "address": "412 Sample Road", "operator": "Lt. Test"})["id"]
    else:
        if why == "pcfd":
            rig.mode("pcfd")
        iid = accept_first(rig)
    if why == "pcfd and back":
        rig.mode("pcfd")
        rig.mode("60control")
    if why == "before this code":
        rig.cad.store.db.execute("DELETE FROM auto_early")
    if why == "closed by hand":
        rig.cad.close(iid, {"disposition": "COMPLETE", "operator": "Lt. Test"})
    if why == "possibly":
        other = rig.cad.create({"type": "STRU", "address": "88 Invented Avenue", "operator": "Lt. Test"})["id"]
        rig.cad.auto.possibly(iid, other)
    kw = {}
    at = 70
    if why == "closed report":
        kw = {"closed": True}
    if why == "old report":
        at, kw = 1300, {"times": {"dispatched": T0 + 30}}          # first seen 21 minutes after its dispatch
    county(rig, at=at, **kw)
    attached = rig.iid()
    if attached != iid:                              # (the report never joins these: an event of its own)
        assert why in ("typed", "closed by hand", "old report") and on_call(rig, iid) == []
        return
    got = inc(rig, iid)
    assert got["auto"] is None or not got["auto"]["tracked"]
    assert on_call(rig, iid) == []


@pytest.mark.parametrize("kind,offered", [("ZZZ UNKNOWN", True), ("ALARM/COMM", False)])
def test_a_pages_mutual_aid_counts_unless_the_county_types_our_own_call(rig, kind, offered):
    iid = accept_first(rig, text="Port Chester Fire Department, your Rescue, mutual aid, fire alarm, 412 Sample Road.")
    county(rig, kind=kind, units=("R40",))
    rig.at(100)
    rig.change_(unit_times={"R40": {"on_location": T0 + 75}}, comments=((T0 + 80, "MA CO'S RETURNED"),))
    assert on_call(rig, iid) == ["R40"]
    assert (release(rig, iid) is not None) is offered
