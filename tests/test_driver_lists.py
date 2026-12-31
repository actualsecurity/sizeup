"""Driver lists (#1393, docs/mobile-api.md sections 10.3 and 10.5): an admin says which rigs a person drives, the rig
choice offers those first, and only their answer moves the rig. Invented people."""
from __future__ import annotations

import json

import pytest

from sizeup import config, rbac
from sizeup.api.v1.switches import FEATURES
from sizeup.cad import driverlists, profiles
from sizeup.cad.store import CadError
from sizeup.responders import CadPeople, CadRigs
from tests.test_manning_hub import Hub as ManningHub
from tests.test_api_v1_responders import VAL, JORDAN, answer, api, listed, profile, rigs  # noqa: F401  (fixtures)

ADMIN = "platform_admin"
OURS = (("E91", "engine"), ("L92", "ladder"), ("U93", "utility"), ("M94", "marine"))
NOT_OURS = (("X2999", "chief"), ("DPT999", "other"), ("EXAMPLE-G", "agency"))


def add_units(cad, units):
    for code, kind in units:
        cad.settings.post("units", {"action": "add", "code": code, "unit": {"kind": kind}, "operator": "Casey"})


@pytest.fixture
def on(rigs):  # noqa: F811
    add_units(rigs.cad, OURS + NOT_OURS)
    rigs.cad.driver_lists = True
    profile(rigs, "val", rank="lieutenant", quals="ecc")     # an officer: offered all without a list (#1475)
    return rigs


def give(api, who, *units, actor=None, action="add"):
    for u in units:
        api.cad.settings.post("driver_lists", {"action": action, "id": int(api.hub.id[who]), "unit": u,
                                               "operator": "Casey"}, actor=actor)


def choice(api, iid, who=VAL):
    return listed(api, iid, who).get("rig_choice")


def names(api, iid, who=VAL, group="rigs"):
    return sorted(r["name"] for r in choice(api, iid, who)[group])


def every(api, iid, who=VAL):
    return sorted(names(api, iid, who) + names(api, iid, who, "others"))


def stored(api, who):
    return api.cad.store.one("SELECT rigs FROM operators WHERE id = ?", (api.hub.id[who],))["rigs"]


def pick(api, iid, rig, seq=1, who=VAL):
    status, got, _ = api.call("PUT", f"/api/v1/me/incidents/{iid}/response", who, answer(seq, rig=api.unit(rig)))
    assert status == 200
    return got["current"]


def audit(api):
    return [(r["key"], json.loads(r["old"]), json.loads(r["new"])) for r in api.cad.settings.audit_log("users")
            if '"rigs"' in r["new"]]


def test_the_flag_is_known_off_and_needs_the_rig_choice():
    assert "driver_lists" in config.MOBILE_FEATURES and "driver_lists" in FEATURES
    on, why = config._runnable(["auth", "responders", "driver_lists"],
                               lambda f: config._mobile_with_env({"mobile": {"enabled": True, "features": f}}, "hub", False))
    assert "driver_lists" not in on and any('needs "rig_choice"' in w for w in why)
    assert rbac.SECTION_TIER["driver_lists"] == "app"


def test_a_list_splits_the_rigs_in_two_groups(on):
    iid = on.hub.call()
    everything = every(on, iid)
    assert {"E91", "L92", "U93", "M94"} <= set(everything)
    assert choice(on, iid)["drives"] is False and "from_list" not in choice(on, iid) and names(on, iid) == []
    give(on, "val", "U93", "M94", "E91")                                     # several, of any kind
    assert names(on, iid) == ["E91", "M94", "U93"] and choice(on, iid)["drives"] is True
    assert choice(on, iid)["from_list"] is True and every(on, iid) == everything
    assert choice(on, iid)["places"]


def test_without_a_list_the_companys_come_first_and_the_rest_are_others(on):
    iid = on.hub.call()
    company(on, "L92", "E91")
    assert [r["name"] for r in choice(on, iid)["rigs"]] == ["L92", "E91"]
    assert "U93" in names(on, iid, group="others") and choice(on, iid)["drives"] is False


def test_everybody_active_is_asked_and_a_non_drivers_pick_is_crew(on):
    iid = on.hub.call()
    assert choice(on, iid, JORDAN)["drives"] is False
    got = pick(on, iid, "U93", who=JORDAN)
    assert got["rig"]["name"] == "U93" and got["crew"] is True
    assert not CadRigs(on.cad).drives(str(on.hub.id["jordan"]), "U93")
    give(on, "jordan", "U93")
    assert CadRigs(on.cad).drives(str(on.hub.id["jordan"]), "U93")


@pytest.mark.parametrize("unit", ["X2999", "DPT999", "E99X", "EXAMPLE-G"])
def test_only_our_own_rigs_can_be_listed(on, unit):
    with pytest.raises(CadError):
        give(on, "val", unit)
    assert stored(on, "val") == ""


def test_a_tie_is_not_a_driver_list(on):
    iid = on.hub.call()
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'L92' WHERE id = ?", (on.hub.id["val"],))
    give(on, "val", "E91")
    assert names(on, iid) == ["E91"] and "L92" in names(on, iid, group="others")


def test_a_rig_not_on_the_list_is_kept_as_crew(on):
    iid = on.hub.call()
    give(on, "val", "E91")
    got = pick(on, iid, "U93")
    assert got["rig"]["name"] == "U93" and got["crew"] is True
    got = pick(on, iid, "E91", seq=2)
    assert got["rig"]["name"] == "E91" and "crew" not in got


def test_a_list_puts_nobody_on_anything_and_gives_nothing(on):
    iid = on.hub.call()

    def state():
        return (on.cad.store.q("SELECT * FROM assignments"), on.cad.recommend(iid, {}),
                [(u["name"], u["status"]) for u in on.cad.store.units()],
                on.cad.store.q("SELECT role, app_role, rank, quals, rig_unit, can_page, can_site FROM operators"))
    was = state()
    give(on, "val", "E91")
    assert state() == was and listed(on, iid)["items"] == []


def test_out_of_service_stays_listed_and_is_not_offered(on):
    iid = on.hub.call()
    give(on, "val", "E91", "U93")
    with on.cad.store.tx() as db:
        db.execute("UPDATE units SET out_of_service = 1 WHERE name = 'E91'")
        on.cad.store.rev += 1
    assert names(on, iid) == ["U93"] and stored(on, "val") == "E91,U93"


def unit_op(api, action, code, **kw):
    api.cad.settings.post("units", {"action": action, "code": code, "operator": "Casey", **kw})


def test_renamed_keeps_its_place_retired_stays_listed_deleted_comes_off(on):
    iid = on.hub.call()
    unit_op(on, "add", "U99", unit={"kind": "utility", "title": "Example Utility", "board": "main"})
    give(on, "val", "U99", "E91")
    unit_op(on, "edit", "U99", unit={"title": "Another Name", "spoken": "utility ninety nine"})
    assert stored(on, "val") == "U99,E91" and "U99" in names(on, iid)
    unit_op(on, "retire", "U99")
    assert stored(on, "val") == "U99,E91" and names(on, iid) == ["E91"]
    unit_op(on, "restore", "U99")
    assert names(on, iid) == ["E91", "U99"]
    unit_op(on, "delete", "U99")
    assert stored(on, "val") == "E91" and audit(on)[0] == ("Val", {"rigs": ["U99", "E91"]}, {"rigs": ["E91"]})


def test_resetting_the_units_takes_an_added_one_off(on):
    kept = next(c for c in on.cad.settings.drivers_page()["units"] if c in on.cad.settings.base.units)   # not added
    give(on, "val", "U93", kept)
    on.cad.settings.post("units", {"action": "reset_section", "operator": "Casey"})
    assert stored(on, "val") == kept


def test_a_list_with_nothing_left_is_not_no_list(on):
    iid = on.hub.call()
    unit_op(on, "add", "U99", unit={"kind": "utility", "board": "main"})
    give(on, "val", "U99")
    unit_op(on, "retire", "U99")
    assert choice(on, iid)["from_list"] is True and choice(on, iid)["rigs"] == []


def test_only_an_admin_writes_it_and_it_is_audited(on):
    for actor in ("viewer", "dispatcher"):
        with pytest.raises(CadError):
            give(on, "val", "E91", actor=actor)
    assert stored(on, "val") == ""
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET role = 'platform_admin' WHERE id = ?", (on.hub.id["jordan"],))
    with pytest.raises(CadError):
        give(on, "jordan", "E91", actor="app_admin")
    give(on, "val", "E91", actor="app_admin")
    give(on, "val", "E91", actor=ADMIN)                                       # again: nothing, not audited twice
    assert audit(on) == [("Val", {"rigs": []}, {"rigs": ["E91"]})]


def test_flag_off_is_as_today(on):
    iid = on.hub.call()
    give(on, "val", "E91")
    give(on, "jordan", "U93")
    on.cad.driver_lists = False
    assert "from_list" not in choice(on, iid) and "L92" in names(on, iid) and choice(on, iid, JORDAN) is None
    assert pick(on, iid, "L92")["rig"]["name"] == "L92"
    with pytest.raises(CadError, match="no settings section"):
        give(on, "val", "U93")
    assert "driver_lists" not in on.cad.settings.page() and stored(on, "val") == "E91"


def test_no_more_database_reads(on, monkeypatch):
    iid = on.hub.call()
    people = CadPeople(on.cad.store, on.cad)
    on.hub.r.rigs = CadRigs(on.cad)
    seen = []
    real = on.cad.store.q
    monkeypatch.setattr(on.cad.store, "q", lambda sql, *a: (seen.append(sql), real(sql, *a))[1])

    def reads():
        for go in (lambda: listed(on, iid), lambda: on.hub.r.shown(iid, people.active())):
            go()                                                             # (warm)
        seen.clear()
        listed(on, iid)
        on.hub.r.shown(iid, people.active())
        return len(seen)
    give(on, "val", "E91")
    give(on, "jordan", "U93")
    with_lists = reads()
    on.cad.driver_lists = False
    assert with_lists == reads()


def test_only_admins_are_sent_the_lists(on):
    from sizeup.cad.api import CadApi
    give(on, "val", "E91")
    api = CadApi(on.cad)

    class Who:
        def __init__(self, email):
            self.email, self.name = email, ""

    def get(path, email):
        status, body, _ = api.get(path, "", Who(email))
        assert status == 200
        return json.loads(body)
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET role = 'platform_admin' WHERE id = ?", (on.hub.id["jordan"],))
    boss = get("/api/cad/settings", "jordan@example.org")
    assert boss["driver_lists"]["lists"] == {str(on.hub.id["val"]): ["E91"]} and "E91" in boss["driver_lists"]["units"]
    assert any('"rigs"' in r["new"] for r in get("/api/cad/settings/audit", "jordan@example.org")["audit"])
    part = on.cad.settings.page("users")                                    # (what the Users section draws first)
    assert part["driver_lists"] == boss["driver_lists"]
    st, body, _ = api.get("/api/cad/settings", "part=users", Who("val@example.org"))
    assert st == 200 and "driver_lists" not in json.loads(body)
    mine = get("/api/cad/settings", "val@example.org")                        # the person themselves too
    assert "driver_lists" not in mine and "rigs" not in json.dumps(mine["operators"])
    assert not any('"rigs"' in r["new"] for r in get("/api/cad/settings/audit", "val@example.org")["audit"])


# -- the list decides (#1475) ------------------------------------------------------------------------------------


def set_kinds(api, qual, *kinds):
    api.cad.settings.post("profiles", {"action": "edit", "list": "quals", "id": qual, "kinds": list(kinds),
                                       "operator": "Casey"})


def test_no_kinds_are_set_until_an_admin_sets_them(on):
    assert [q["kinds"] for q in on.cad.settings.profile_lists()["quals"]] == [[], [], []]


@pytest.mark.parametrize("rank,quals", [("", "ecc"), ("lieutenant", "ecc"), ("lieutenant", ""), ("", "lcc")])
def test_without_a_list_everybody_asked_is_offered_what_they_were_whatever_the_kinds(on, rank, quals):
    iid = on.hub.call()
    everything = every(on, iid)
    set_kinds(on, "ecc", "engine")
    set_kinds(on, "lcc", "ladder", "tower")
    profile(on, "val", rank=rank, quals=quals)
    assert every(on, iid) == everything and "from_list" not in choice(on, iid)
    assert pick(on, iid, "L92")["rig"]["name"] == "L92"                        # outside their kinds: kept


def test_a_list_counts_and_the_qualifications_then_dont(on):
    iid = on.hub.call()
    profile(on, "val", quals="ecc")
    give(on, "val", "L92")
    assert names(on, iid) == ["L92"]


def test_the_kinds_are_a_setting(on):
    set_kinds(on, "ecc", "ladder", "engine")
    assert on.cad.settings.profile_lists()["quals"][0]["kinds"] == ["engine", "ladder"]
    for bad in (["boat"], "engine", ["chief"]):
        with pytest.raises(CadError):
            set_kinds_raw(on, bad)


def set_kinds_raw(api, kinds):
    api.cad.settings.post("profiles", {"action": "edit", "list": "quals", "id": "ecc", "kinds": kinds, "operator": "Casey"})


def test_the_page_is_given_the_kinds_the_check_takes(on):
    served = on.cad.settings.profiles_page()["unit_kinds"]
    assert {"id": "engine", "name": "Engine"} in served
    ids = [k["id"] for k in served]
    assert "chief" not in ids and "ems" not in ids and len(ids) == len(set(ids))
    set_kinds(on, "ecc", *ids)                                            # every one served is taken
    for other in {k["id"] for k in on.cad.lists.unit_kinds} - set(ids):
        with pytest.raises(CadError):
            set_kinds(on, "ecc", other)


def test_an_edit_without_kinds_leaves_them_and_an_empty_list_clears_them(on):
    def ecc():
        return on.cad.settings.profile_lists()["quals"][0]
    set_kinds(on, "ecc", "engine")
    on.cad.settings.post("profiles", {"action": "edit", "list": "quals", "id": "ecc", "driver": True, "operator": "Casey"})
    assert ecc()["kinds"] == ["engine"]
    set_kinds(on, "ecc")
    assert ecc()["kinds"] == []


def test_a_pick_sent_again_is_crew_once_their_list_no_longer_has_it(on):
    iid = on.hub.call()
    assert pick(on, iid, "L92")["rig"]["name"] == "L92"
    give(on, "val", "E91")
    got = pick(on, iid, "L92", seq=2)                                          # an ETA changed, say
    assert got["rig"]["name"] == "L92" and got["crew"] is True


def test_a_list_all_out_of_service_offers_nothing_and_the_answer_gets_through(on):
    iid = on.hub.call()
    give(on, "val", "E91")
    with on.cad.store.tx() as db:
        db.execute("UPDATE units SET out_of_service = 1 WHERE name = 'E91'")
        on.cad.store.rev += 1
    assert choice(on, iid)["rigs"] == []
    status, got, _ = on.call("PUT", f"/api/v1/me/incidents/{iid}/response", VAL, answer(1))
    assert status == 200 and got["current"]["status"] == "responding" and "rig" not in got["current"]


def test_due_first_then_the_companys_and_spares_last(on):
    iid = on.hub.call()
    on.hub.r.rigs.available = lambda cards: [
        {"id": n, "name": n, "title": "", "kind": "engine", "spare": spare, "due": due, "station": ""}
        for n, spare, due in (("E58", False, False), ("E59", True, False), ("E60", False, True), ("E61", False, False))]
    give(on, "val", "E58", "E59", "E60", "E61")
    company(on, "E61", "E59")
    assert [r["name"] for r in choice(on, iid)["rigs"]] == ["E60", "E61", "E58", "E59"]


def company(api, *rigs):
    post = api.cad.settings.post
    post("profiles", {"action": "add", "list": "companies", "name": "Example Co.", "firehouse": "", "operator": "Casey"})
    cid = api.cad.settings.profile_lists()["companies"][-1]["id"]
    for rig in rigs:
        post("profiles", {"action": "add_rig", "list": "companies", "id": cid, "rig": rig, "operator": "Casey"})
    with api.cad.store.tx() as db:
        db.execute("UPDATE operators SET company = ? WHERE id = ?", (cid, api.hub.id["val"]))
        api.cad.store.rev += 1


def test_their_primary_unit_is_not_narrowed_by_the_list(on):
    have = [{"id": "co", "rigs": ["E91", "L92"]}]
    row = {"id": int(on.hub.id["val"]), "company": "co", "primary_unit": "", "rig_unit": ""}
    for rigs in ("", "L92", "U93"):
        assert profiles.primary_units(on.cad.store, have, [{**row, "rigs": rigs}]) == {row["id"]: "E91"}


def test_off_their_list_it_is_not_taken_and_their_companys_come_first(on):
    iid = on.hub.call()
    post = on.cad.settings.post
    post("profiles", {"action": "add", "list": "companies", "name": "Example Co.", "firehouse": "",
                      "operator": "Casey"})
    company = on.cad.settings.profile_lists()["companies"][-1]["id"]
    for rig in ("E91", "L92"):
        post("profiles", {"action": "add_rig", "list": "companies", "id": company, "rig": rig, "operator": "Casey"})
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET company = ? WHERE id = ?", (company, on.hub.id["val"]))
        on.cad.store.rev += 1
    give(on, "val", "E60", "L92")                                           # (the board has E60 first)
    assert [r["name"] for r in choice(on, iid)["rigs"]] == ["L92", "E60"]
    status, got, _ = on.call("PUT", f"/api/v1/me/incidents/{iid}/response", VAL, answer(1))
    assert status == 200 and "rig" not in got["current"]
    assert got.get("my_unit") is None


# -- crew: not the rig's driver as far as is known (#1678) --------------------------------------------------------------


def crew(api, iid):
    return {x["person"]["name"]: x.get("crew", False) for x in listed(api, iid)["items"]}


def test_crew_is_whoever_does_not_drive_it_and_the_second_driver(on):
    iid = on.hub.call()
    give(on, "val", "E91", "L92")
    give(on, "jordan", "E91")
    assert "crew" not in pick(on, iid, "E91")
    on.hub.clock.t += 30
    assert pick(on, iid, "E91", who=JORDAN)["crew"] is True             # a second driver
    assert crew(on, iid) == {"Val": False, "Jordan": True}
    on.hub.clock.t += 30
    pick(on, iid, "E91", seq=2)                            # sent again (a new ETA): still the first
    assert crew(on, iid) == {"Val": False, "Jordan": True}
    assert "crew" not in pick(on, iid, "L92", seq=3)       # another rig: the next driver is no longer crew
    assert crew(on, iid) == {"Val": False, "Jordan": False}
    on.hub.clock.t += 30
    assert pick(on, iid, "E91", seq=4)["crew"] is True     # and the other way round now
    assert crew(on, iid) == {"Val": True, "Jordan": False}
    status, got, _ = on.call("PUT", f"/api/v1/me/incidents/{iid}/response", JORDAN,
                             answer(5, status="not_coming", to=None))
    assert status == 200 and crew(on, iid) == {"Val": False, "Jordan": False}


def test_somebody_without_the_rig_on_their_list_is_crew_also_when_first(on):
    iid = on.hub.call()
    profile(on, "jordan", rank="lieutenant")               # offered every rig, drives none
    give(on, "val", "E91")
    assert pick(on, iid, "E91", who=JORDAN)["crew"] is True
    on.hub.clock.t += 30
    assert "crew" not in pick(on, iid, "E91")              # its driver, though second
    assert crew(on, iid) == {"Val": False, "Jordan": True}


def test_without_driver_lists_the_second_is_crew(on):
    on.cad.driver_lists = False
    profile(on, "jordan", rank="lieutenant")
    iid = on.hub.call()
    assert "crew" not in pick(on, iid, "E91")
    on.hub.clock.t += 30
    assert pick(on, iid, "E91", who=JORDAN)["crew"] is True


def test_one_who_said_not_in_the_rig_is_crew_and_the_next_driver_is_the_driver(on):
    iid = on.hub.call()
    give(on, "val", "E91")
    give(on, "jordan", "E91")
    pick(on, iid, "E91")
    on.hub.clock.t += 30
    pick(on, iid, "E91", who=JORDAN)
    unit = str(next(u["id"] for u in on.cad.store.units() if u["name"] == "E91"))
    with on.hub.r._tx() as db:
        db.execute("INSERT INTO responder_follow_no (person, unit, incident) VALUES (?, ?, ?)",
                   (on.hub.id["val"], unit, int(iid)))
    assert crew(on, iid) == {"Val": True, "Jordan": False}


def test_a_chief_is_the_driver_of_their_own_car(on):
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'X2999' WHERE id = ?", (on.hub.id["val"],))
    got = CadRigs(on.cad).drivers([str(on.hub.id["val"]), str(on.hub.id["jordan"])])
    assert got == {str(on.hub.id["val"]): {"X2999"}, str(on.hub.id["jordan"]): set()}


def test_crew_reaches_the_website(on):
    from sizeup.cad.api import CadApi
    iid = on.hub.call()
    give(on, "val", "E91")
    pick(on, iid, "L92")

    class Who:
        email, name = "val@example.org", ""
    status, body, _ = CadApi(on.cad).get("/api/cad/responders", "", Who())
    assert status == 200 and json.loads(body)["calls"][str(iid)]["items"][0]["crew"] is True


def test_a_driver_the_hub_wrote_an_answer_for_keeps_their_turn(on):
    iid = on.hub.call()
    give(on, "val", "L92")
    give(on, "jordan", "L92")
    rig = on.unit("L92")
    val = str(on.hub.id["val"])
    on.hub.r.hub_answer(val, iid, {"id": rig, "name": "L92"})                 # taken along in it
    on.hub.clock.t += 10
    pick(on, iid, "L92", who=JORDAN)
    on.hub.clock.t += 10
    on.hub.r.hub_leave(val, iid, rig, arrived=True)                           # ... and there
    assert crew(on, iid) == {"Val": False, "Jordan": True}


def test_taking_back_an_automatic_answer_says_crew(on):
    iid = on.hub.call()
    give(on, "val", "E91")
    pick(on, iid, "L92")
    got = on.hub.r.set_response(str(on.hub.id["val"]), "any-phone", iid, {"status": "withdrawn", "seq": 2, "age_s": 0},
                                True)
    assert got["current"]["crew"] is True


# -- rig ties move into driver lists (#1503) ------------------------------------------------------------------------


def tie(api, who, unit):
    with api.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = ?, rig_phone = 'a-phone' WHERE id = ?", (unit, api.hub.id[who]))


def tied_to(api, who):
    return api.cad.store.one("SELECT rig_unit FROM operators WHERE id = ?", (api.hub.id[who],))["rig_unit"]


def test_a_rig_tie_moves_to_the_drivers_list_once_and_is_logged(on):
    tie(on, "val", "E91")
    tie(on, "jordan", "X2999")                                                  # a chief's car: stays
    give(on, "val", "L92")
    on.cad.settings.move_rig_ties()
    on.cad.settings.move_rig_ties()
    assert stored(on, "val") == "L92,E91" and tied_to(on, "val") == ""
    assert stored(on, "jordan") == "" and tied_to(on, "jordan") == "X2999"
    log = on.cad.settings.audit_log("users")
    assert sum(r["operator"].endswith("drivers lists") for r in log) == 2       # the list, and the tie gone


def test_a_tie_the_list_already_has_adds_nothing(on):
    give(on, "val", "E91")
    tie(on, "val", "E91")
    before = audit(on)
    on.cad.settings.move_rig_ties()
    assert stored(on, "val") == "E91" and audit(on) == before and tied_to(on, "val") == ""


def test_without_driver_lists_no_tie_moves(on):
    tie(on, "val", "E91")
    on.cad.driver_lists = False
    on.cad.settings.move_rig_ties()
    assert tied_to(on, "val") == "E91" and stored(on, "val") == ""


def test_tying_a_rig_puts_it_on_the_list_instead(on):
    out = on.cad.settings.post("rig_location", {"action": "tie", "id": int(on.hub.id["val"]), "unit": "E91",
                                                "operator": "Casey"})
    assert out["rig_location"]["ties"] == {} and out["driver_lists"]["lists"][str(on.hub.id["val"])] == ["E91"]
    assert "X2999" in out["rig_location"]["cars"] and "E91" not in out["rig_location"]["cars"]


def test_a_tied_person_with_nothing_else_keeps_their_shown_unit(on):
    tie(on, "val", "E91")
    on.cad.settings.move_rig_ties()
    row = on.cad.store.one("SELECT primary_unit FROM operators WHERE id = ?", (on.hub.id["val"],))
    assert row["primary_unit"] == "E91"
    assert profiles.primary_units(on.cad.store, [])[int(on.hub.id["val"])] == "E91"


def test_chiefs_cars_alone_are_looked_at_once(on, monkeypatch):
    tie(on, "jordan", "X2999")
    on.cad.settings.move_rig_ties()
    monkeypatch.setattr(on.cad.settings, "drivers_page", lambda *a: pytest.fail("read again"))
    on.cad.settings.move_rig_ties()


def test_a_moved_answer_that_carries_when_they_named_the_rig_keeps_that_turn(on):
    iid = on.hub.call()
    give(on, "val", "L92")
    give(on, "jordan", "L92")
    rig = {"id": on.unit("L92"), "name": "L92"}
    body = {"status": "responding", "to": "scene", "eta_at": None, "rig": rig, "by_hub": True}
    now = on.hub.clock.t
    # (written in the other order than they named it: Jordan's row is older, Val named the rig first)
    for who, named in (("jordan", now - 20), ("val", now - 60)):
        with on.hub.r._tx() as db:
            on.hub.r._hub_row(db, str(on.hub.id[who]), iid, {**body, "rig_at": named})
        on.hub.clock.t += 5
    assert crew(on, iid) == {"Val": False, "Jordan": True}
