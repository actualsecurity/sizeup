"""Driver lists (#1393, docs/mobile-api.md sections 10.3 and 10.5): an admin says which rigs a person drives, the rig
choice offers only those, and that is all a list does. Invented people."""
from __future__ import annotations

import json

import pytest

from sizeup import config, rbac
from sizeup.api.v1.switches import FEATURES
from sizeup.cad import profiles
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


def names(api, iid, who=VAL):
    return sorted(r["name"] for r in choice(api, iid, who)["rigs"])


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


def test_a_list_offers_only_those_and_no_list_all(on):
    iid = on.hub.call()
    everything = names(on, iid)
    assert {"E91", "L92", "U93", "M94"} <= set(everything) and "from_list" not in choice(on, iid)
    give(on, "val", "U93", "M94", "E91")                                     # several, of any kind
    assert names(on, iid) == ["E91", "M94", "U93"] and choice(on, iid)["from_list"] is True
    assert choice(on, iid)["places"]
    give(on, "val", "U93", "M94", "E91", action="remove")
    assert names(on, iid) == everything and "from_list" not in choice(on, iid)


def test_a_list_is_enough_to_be_asked(on):
    iid = on.hub.call()
    assert choice(on, iid, JORDAN) is None
    give(on, "jordan", "U93")
    assert names(on, iid, JORDAN) == ["U93"]
    assert pick(on, iid, "U93", who=JORDAN)["rig"]["name"] == "U93"
    on.cad.profiles = False                                                  # (the list is no title)
    assert names(on, iid, JORDAN) == ["U93"] and choice(on, iid) is None


@pytest.mark.parametrize("unit", ["X2999", "DPT999", "E99X", "EXAMPLE-G"])
def test_only_our_own_rigs_can_be_listed(on, unit):
    with pytest.raises(CadError):
        give(on, "val", unit)
    assert stored(on, "val") == ""


def test_a_tied_person_is_offered_the_list_and_their_unit(on):
    iid = on.hub.call()
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'L92' WHERE id = ?", (on.hub.id["val"],))
    give(on, "val", "E91")
    assert names(on, iid) == ["E91", "L92"]


def test_a_rig_not_on_the_list_is_left_out_and_the_answer_stands(on):
    iid = on.hub.call()
    before = pick(on, iid, "L92")
    give(on, "val", "E91")
    assert before["rig"]["name"] == "L92" and choice(on, iid)["from_list"]
    assert [x["rig"]["name"] for x in listed(on, iid)["items"]] == ["L92"]    # picked before: it stands
    got = pick(on, iid, "L92", seq=2)
    assert got["status"] == "responding" and "rig" not in got
    assert pick(on, iid, "E91", seq=3)["rig"]["name"] == "E91"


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

OTHERS = {"U93", "M94"}                       # (kinds no qualification names)


def kinds(api, *units):
    have = {u["name"]: u["kind"] for u in api.cad.store.units()}
    return {have[u] for u in units}


@pytest.mark.parametrize("quals,drives", [("ecc", {"engine"}), ("lcc", {"ladder", "tower"}),
                                          ("ecc,rcc", {"engine", "rescue"})])
def test_without_a_list_a_driver_is_offered_the_kinds_their_qualifications_stand_for(on, quals, drives):
    iid = on.hub.call()
    profile(on, "val", quals=quals)
    got = names(on, iid)
    assert got and kinds(on, *got) <= drives | {"utility", "marine"} and OTHERS <= set(got)
    assert "from_list" not in choice(on, iid)


def test_an_officer_is_offered_all_whatever_they_drive(on):
    iid = on.hub.call()
    everything = names(on, iid)
    profile(on, "val", rank="lieutenant", quals="ecc")
    assert names(on, iid) == everything


def test_a_list_counts_and_the_qualifications_then_dont(on):
    iid = on.hub.call()
    profile(on, "val", quals="ecc")
    give(on, "val", "L92")
    assert names(on, iid) == ["L92"]


def test_the_kinds_are_a_setting(on):
    iid = on.hub.call()
    profile(on, "val", quals="ecc")
    post = on.cad.settings.post
    assert "L92" not in names(on, iid)
    post("profiles", {"action": "edit", "list": "quals", "id": "ecc", "kinds": ["engine", "ladder"], "operator": "Casey"})
    assert {"E91", "L92"} <= set(names(on, iid)) and "R40" not in names(on, iid)
    post("profiles", {"action": "edit", "list": "quals", "id": "ecc", "kinds": [], "operator": "Casey"})
    assert {"E91", "L92", "R40"} <= set(names(on, iid))
    for bad in (["boat"], "engine", ["chief"]):
        with pytest.raises(CadError):
            post("profiles", {"action": "edit", "list": "quals", "id": "ecc", "kinds": bad, "operator": "Casey"})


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


def test_without_driver_lists_the_qualifications_narrow_nothing(on):
    iid = on.hub.call()
    everything = names(on, iid)
    on.cad.driver_lists = False
    profile(on, "val", quals="ecc")
    assert names(on, iid) == everything


@pytest.mark.parametrize("qual,manned", [("lcc", True), ("ecc", False)])
def test_without_a_list_only_the_kinds_they_are_qualified_for_are_manned(tmp_path, qual, manned):
    hub = ManningHub(tmp_path)
    hub.cad.profiles = True
    ava = hub.member("Ava Sample")
    hub.cad.settings.post("profiles", {"action": "add", "list": "companies", "name": "Example Co.",
                                       "firehouse": hub.house, "operator": "x"})
    company = hub.cad.settings.profile_lists()["companies"][-1]["id"]
    hub.cad.settings.post("profiles", {"action": "add_rig", "list": "companies", "id": company, "rig": "L31",
                                       "operator": "x"})
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET company = ?, quals = ? WHERE id = ?", (company, qual, int(ava.id)))
        hub.cad.store.rev += 1
    hub.duty(ava)
    hub.turn()
    assert (hub.units(ava)["L31"].get("manning", {}).get("state") == "manned") is manned
