"""Driver lists (#1393, docs/mobile-api.md sections 10.3 and 10.5): an admin says which rigs a person drives, the rig
choice offers only those, and that is all a list does. Invented people."""
from __future__ import annotations

import json

import pytest

from sizeup import config, rbac
from sizeup.api.v1.switches import FEATURES
from sizeup.cad.store import CadError
from sizeup.responders import CadPeople, CadRigs
from tests.test_api_v1_responders import VAL, JORDAN, answer, api, listed, profile, rigs  # noqa: F401  (fixtures)

ADMIN = "platform_admin"


@pytest.fixture
def on(rigs):  # noqa: F811
    rigs.cad.driver_lists = True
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
    assert {"E60", "L31", "U65", "M40"} <= set(everything) and "from_list" not in choice(on, iid)
    give(on, "val", "U65", "M40", "E60")                                     # several, of any kind
    assert names(on, iid) == ["E60", "M40", "U65"] and choice(on, iid)["from_list"] is True
    assert choice(on, iid)["places"]
    give(on, "val", "U65", "M40", "E60", action="remove")
    assert names(on, iid) == everything and "from_list" not in choice(on, iid)


def test_a_list_is_enough_to_be_asked(on):
    iid = on.hub.call()
    assert choice(on, iid, JORDAN) is None
    give(on, "jordan", "U65")
    assert names(on, iid, JORDAN) == ["U65"]
    assert pick(on, iid, "U65", who=JORDAN)["rig"]["name"] == "U65"
    on.cad.profiles = False                                                  # (the list is no title)
    assert names(on, iid, JORDAN) == ["U65"] and choice(on, iid) is None


@pytest.mark.parametrize("unit", ["2391", "DPT239", "E58X", "CONED-G"])
def test_only_our_own_rigs_can_be_listed(on, unit):
    with pytest.raises(CadError):
        give(on, "val", unit)
    assert stored(on, "val") == ""


def test_a_tied_person_is_offered_the_list_and_their_unit(on):
    iid = on.hub.call()
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET rig_unit = 'L31' WHERE id = ?", (on.hub.id["val"],))
    give(on, "val", "E60")
    assert names(on, iid) == ["E60", "L31"]


def test_a_rig_not_on_the_list_is_left_out_and_the_answer_stands(on):
    iid = on.hub.call()
    before = pick(on, iid, "L31")
    give(on, "val", "E60")
    assert before["rig"]["name"] == "L31" and choice(on, iid)["from_list"]
    assert [x["rig"]["name"] for x in listed(on, iid)["items"]] == ["L31"]    # picked before: it stands
    got = pick(on, iid, "L31", seq=2)
    assert got["status"] == "responding" and "rig" not in got
    assert pick(on, iid, "E60", seq=3)["rig"]["name"] == "E60"


def test_a_list_puts_nobody_on_anything_and_gives_nothing(on):
    iid = on.hub.call()

    def state():
        return (on.cad.store.q("SELECT * FROM assignments"), on.cad.recommend(iid, {}),
                [(u["name"], u["status"]) for u in on.cad.store.units()],
                on.cad.store.q("SELECT role, app_role, rank, quals, rig_unit, can_page, can_site FROM operators"))
    was = state()
    give(on, "val", "E60")
    assert state() == was and listed(on, iid)["items"] == []


def test_out_of_service_stays_listed_and_is_not_offered(on):
    iid = on.hub.call()
    give(on, "val", "E60", "U65")
    with on.cad.store.tx() as db:
        db.execute("UPDATE units SET out_of_service = 1 WHERE name = 'E60'")
        on.cad.store.rev += 1
    assert names(on, iid) == ["U65"] and stored(on, "val") == "E60,U65"


def unit_op(api, action, code, **kw):
    api.cad.settings.post("units", {"action": action, "code": code, "operator": "Casey", **kw})


def test_renamed_keeps_its_place_retired_stays_listed_deleted_comes_off(on):
    iid = on.hub.call()
    unit_op(on, "add", "U99", unit={"kind": "utility", "title": "Example Utility", "board": "main"})
    give(on, "val", "U99", "E60")
    unit_op(on, "edit", "U99", unit={"title": "Another Name", "spoken": "utility ninety nine"})
    assert stored(on, "val") == "U99,E60" and "U99" in names(on, iid)
    unit_op(on, "retire", "U99")
    assert stored(on, "val") == "U99,E60" and names(on, iid) == ["E60"]
    unit_op(on, "restore", "U99")
    assert names(on, iid) == ["E60", "U99"]
    unit_op(on, "delete", "U99")
    assert stored(on, "val") == "E60" and audit(on)[0] == ("Val", {"rigs": ["U99", "E60"]}, {"rigs": ["E60"]})


def test_resetting_the_units_takes_an_added_one_off(on):
    unit_op(on, "add", "U99", unit={"kind": "utility", "board": "main"})
    give(on, "val", "U99", "E60")
    on.cad.settings.post("units", {"action": "reset_section", "operator": "Casey"})
    assert stored(on, "val") == "E60"


def test_a_list_with_nothing_left_is_not_no_list(on):
    iid = on.hub.call()
    unit_op(on, "add", "U99", unit={"kind": "utility", "board": "main"})
    give(on, "val", "U99")
    unit_op(on, "retire", "U99")
    assert choice(on, iid)["from_list"] is True and choice(on, iid)["rigs"] == []


def test_only_an_admin_writes_it_and_it_is_audited(on):
    for actor in ("viewer", "dispatcher"):
        with pytest.raises(CadError):
            give(on, "val", "E60", actor=actor)
    assert stored(on, "val") == ""
    with on.cad.store.tx() as db:
        db.execute("UPDATE operators SET role = 'platform_admin' WHERE id = ?", (on.hub.id["jordan"],))
    with pytest.raises(CadError):
        give(on, "jordan", "E60", actor="app_admin")
    give(on, "val", "E60", actor="app_admin")
    give(on, "val", "E60", actor=ADMIN)                                       # again: nothing, not audited twice
    assert audit(on) == [("Val", {"rigs": []}, {"rigs": ["E60"]})]


def test_flag_off_is_as_today(on):
    iid = on.hub.call()
    give(on, "val", "E60")
    give(on, "jordan", "U65")
    on.cad.driver_lists = False
    assert "from_list" not in choice(on, iid) and "L31" in names(on, iid) and choice(on, iid, JORDAN) is None
    assert pick(on, iid, "L31")["rig"]["name"] == "L31"
    with pytest.raises(CadError, match="no settings section"):
        give(on, "val", "U65")
    assert "driver_lists" not in on.cad.settings.page() and stored(on, "val") == "E60"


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
    give(on, "val", "E60")
    give(on, "jordan", "U65")
    with_lists = reads()
    on.cad.driver_lists = False
    assert with_lists == reads()


def test_only_admins_are_sent_the_lists(on):
    from sizeup.cad.api import CadApi
    give(on, "val", "E60")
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
    assert boss["driver_lists"]["lists"] == {str(on.hub.id["val"]): ["E60"]} and "E60" in boss["driver_lists"]["units"]
    assert any('"rigs"' in r["new"] for r in get("/api/cad/settings/audit", "jordan@example.org")["audit"])
    mine = get("/api/cad/settings", "val@example.org")                        # the person themselves too
    assert "driver_lists" not in mine and "rigs" not in json.dumps(mine["operators"])
    assert not any('"rigs"' in r["new"] for r in get("/api/cad/settings/audit", "val@example.org")["audit"])
