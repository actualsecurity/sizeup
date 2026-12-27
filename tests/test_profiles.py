"""Member profiles (#1273, sizeup/cad/profiles.py): the admins' companies and titles, a person's own company, the app
role, and who may write each. Every name, company and firehouse is invented."""

import json
import sqlite3
import threading

import pytest

from sizeup import rbac
from sizeup.cad import mapview, profiles
from sizeup.cad.api import CadApi
from sizeup.cad.store import PERSON, CadError, Store
from sizeup.cloud.access import Identity
from sizeup.responders import CadPeople, CadRigs
from tests.test_cad import make_cad
from tests.test_roles import AMY, CASEY, DEE, JORDAN, VAL, call, people

HOUSES = [{"id": "example-1", "name": "Example Firehouse 1", "ll": [20.0, 10.0]},
          {"name": "No id yet", "ll": [20.1, 10.1]}]


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(mapview, "load_firehouses", lambda *a: HOUSES)
    a = CadApi(make_cad(tmp_path))
    a.cad.profiles = True
    a.ids = people(a.cad)
    return a


def get(api, path, email=None):
    code, raw, _ = api.get(path, "", Identity(email=email) if email else None)
    return code, json.loads(raw) if raw[:1] == b"{" else raw


def admin(api, email=CASEY, **body):
    return call(api, "/api/cad/settings/profiles", body, email)


def company(api, name="Example Engine Co.", firehouse="example-1"):
    assert admin(api, action="add", list="companies", name=name, firehouse=firehouse)[0] == 200
    return api.cad.settings.profile_lists()["companies"][-1]["id"]


def person(api, name):
    return next(p for p in api.cad.settings.page()["operators"] if p["name"] == name)


def test_the_titles_start_with_defaults_and_the_companies_empty(api):
    have = api.cad.settings.profile_lists()
    assert have["companies"] == []
    assert [r["short"] for r in have["ranks"]] == ["CHIEF", "A/C", "CPT", "LT"]
    assert [q["short"] for q in have["quals"]] == ["ECC", "LCC", "RCC"]
    assert get(api, "/api/cad/settings", CASEY)[1]["profiles"]["sites"] == [{"id": "example-1", "name": "Example Firehouse 1"}]


def test_a_person_sets_their_own_company_and_nothing_else(api):
    cid = company(api)
    assert get(api, "/api/cad/whoami", VAL)[1]["profile"] is True
    code, me = call(api, "/api/cad/profile", {"company": cid}, VAL)          # a viewer too
    assert code == 200 and me["company"] == cid and me["app_role"] == "firefighter"
    assert me["companies"] == [{"id": cid, "name": "Example Engine Co.", "home": "Example Firehouse 1"}]
    assert person(api, "Val")["company"] == cid and person(api, "Jordan")["company"] == ""
    for extra in ({"rank": "chief"}, {"quals": ["ecc"]}, {"app_role": "officer"}, {"id": api.ids["Jordan"]}):
        assert call(api, "/api/cad/profile", {"company": cid, **extra}, VAL)[0] == 400
    assert call(api, "/api/cad/profile", {"company": "nowhere"}, VAL)[0] == 400
    assert call(api, "/api/cad/profile", {"company": ""}, VAL)[1]["company"] == ""


def test_only_an_active_signed_in_person(api):
    assert call(api, "/api/cad/profile", {"company": ""})[0] == 403
    assert get(api, "/api/cad/profile")[0] == 403
    assert call(api, "/api/cad/profile", {"company": ""}, DEE)[0] == 403


def test_only_admins_set_titles_and_the_lists(api):
    jordan = api.ids["Jordan"]
    for email in (JORDAN, VAL, DEE):
        for body in ({"action": "assign", "id": jordan, "rank": "chief"}, {"action": "assign", "id": jordan, "app_role": "officer"},
                     {"action": "add", "list": "quals", "name": "Driver", "short": "DRV"}):
            assert admin(api, email, **body)[0] == 403, (email, body)
    with pytest.raises(CadError):                                             # where the write happens, too
        api.cad.settings.post("profiles", {"action": "assign", "id": jordan, "rank": "chief"}, actor="dispatcher")
    assert admin(api, AMY, action="assign", id=jordan, rank="captain", quals=["rcc", "ecc"], app_role="officer")[0] == 200
    got = person(api, "Jordan")
    assert (got["rank"], got["quals"], got["app_role"]) == ("captain", ["ecc", "rcc"], "officer")
    assert api.cad.settings.standing(JORDAN)["may"] == "dispatcher"            # a title and an app role give nothing


def test_an_app_admin_sets_nothing_on_a_platform_admin(api):
    casey = api.ids["Casey"]
    assert admin(api, AMY, action="assign", id=casey, rank="chief")[0] == 403
    assert admin(api, AMY, action="assign", id=casey, app_role="officer")[0] == 403
    assert person(api, "Casey")["rank"] == ""
    assert admin(api, CASEY, action="assign", id=casey, rank="chief")[0] == 200


def test_a_title_gives_no_access(api):
    assert admin(api, action="assign", id=api.ids["Val"], rank="chief", quals=["ecc"], app_role="officer")[0] == 200
    assert api.cad.settings.standing(VAL)["may"] == "viewer"
    assert call(api, "/api/cad/incident", {}, VAL)[0] == 403


def test_removing_an_item_takes_it_off_everyone(api):
    cid, jordan = company(api), api.ids["Jordan"]
    admin(api, action="assign", id=jordan, company=cid, rank="lieutenant", quals=["ecc", "lcc"])
    for body in ({"list": "companies", "id": cid}, {"list": "ranks", "id": "lieutenant"}, {"list": "quals", "id": "ecc"}):
        assert admin(api, action="remove", **body)[0] == 200
    got = person(api, "Jordan")
    assert (got["company"], got["rank"], got["quals"]) == ("", "", ["lcc"])


def test_the_lists_are_checked(api):
    assert admin(api, action="add", list="companies", name="Co.", firehouse="nowhere")[0] == 400
    company(api)
    assert admin(api, action="add", list="companies", name="example engine co.")[0] == 400
    assert admin(api, action="add", list="quals", name="Again", short="ecc")[0] == 400
    assert admin(api, action="move", list="ranks", id="captain", up=True)[0] == 200
    assert [r["id"] for r in api.cad.settings.profile_lists()["ranks"]][1] == "captain"


def test_what_others_see_is_left_out_when_there_is_nothing(api):
    have = api.cad.settings.profile_lists()
    assert profiles.person_fields({}, have, set()) == {}
    assert profiles.person_fields({"rank": "gone", "quals": "lcc", "app_role": "officer"}, have, set()) == {
        "quals": [{"id": "lcc", "short": "LCC", "name": "Ladder Company Chauffeur"}]}


def test_an_import_keeps_the_lists_and_who_has_what(api):
    cid = company(api)
    admin(api, action="assign", id=api.ids["Jordan"], company=cid, app_role="chauffeur")
    data = api.cad.settings_export()
    assert "profiles" not in data["overrides"]
    assert call(api, "/api/cad/settings/import", {"action": "apply", "settings": data}, CASEY)[0] == 200
    assert (person(api, "Jordan")["company"], person(api, "Jordan")["app_role"]) == (cid, "chauffeur")


def test_off_nothing_shows_and_nothing_is_written(api):
    api.cad.profiles = False
    assert "profile" not in get(api, "/api/cad/whoami", CASEY)[1]
    assert "profiles" not in get(api, "/api/cad/settings", CASEY)[1]
    assert get(api, "/api/cad/profile", CASEY)[0] == 404
    assert call(api, "/api/cad/profile", {"company": ""}, CASEY)[0] == 404


def test_off_the_section_is_refused_like_an_unknown_one(api):
    api.cad.profiles = False
    for email, body in ((AMY, {"action": "assign", "id": api.ids["Jordan"], "rank": "captain"}),
                        (CASEY, {"action": "add", "list": "quals", "name": "Driver", "short": "DRV"})):
        code, got = admin(api, email, **body)
        assert code == 400 and "no settings section" in got["error"]
    assert api.cad.settings.section("profiles") == {}
    assert api.cad.store.one("SELECT rank FROM operators WHERE id = ?", (api.ids["Jordan"],))["rank"] == ""


def test_an_app_admin_takes_nothing_from_a_platform_admin_through_the_lists(api):
    cid, casey, jordan = company(api), api.ids["Casey"], api.ids["Jordan"]
    assert admin(api, action="assign", id=casey, company=cid, rank="captain", quals=["ecc"])[0] == 200
    assert admin(api, action="assign", id=jordan, rank="lieutenant")[0] == 200
    for body in ({"list": "companies", "id": cid}, {"list": "ranks", "id": "captain"}, {"list": "quals", "id": "ecc"}):
        code, got = admin(api, AMY, action="remove", **body)
        assert code == 403 and "platform admin has to remove" in got["error"] and "Casey" not in got["error"], body
    got = person(api, "Casey")
    assert (got["company"], got["rank"], got["quals"]) == (cid, "captain", ["ecc"])
    # renaming and reordering are an app admin's, and so is removing what no platform admin has
    assert admin(api, AMY, action="edit", list="ranks", id="captain", name="Company Captain")[0] == 200
    assert admin(api, AMY, action="move", list="ranks", id="captain", up=True)[0] == 200
    assert admin(api, AMY, action="remove", list="ranks", id="lieutenant")[0] == 200
    assert admin(api, CASEY, action="remove", list="ranks", id="captain")[0] == 200


def test_each_person_a_removal_clears_has_an_audit_line(api):
    cid = company(api)
    for name in ("Jordan", "Val"):
        admin(api, action="assign", id=api.ids[name], company=cid, quals=["ecc", "lcc"])
    before = len(api.cad.settings.audit_log("users"))
    assert admin(api, action="remove", list="quals", id="ecc")[0] == 200
    assert admin(api, action="remove", list="companies", id=cid)[0] == 200
    new = api.cad.settings.audit_log("users")[:len(api.cad.settings.audit_log("users")) - before]
    got = {(r["key"], r["old"], r["new"]) for r in new if r["key"] in ("Jordan", "Val")}
    assert got == {(n, json.dumps(a, separators=(",", ":")), json.dumps(b, separators=(",", ":")))
                   for n in ("Jordan", "Val") for a, b in (({"quals": ["ecc", "lcc"]}, {"quals": ["lcc"]}),
                                                           ({"company": cid}, {"company": ""}))}


def test_their_own_company_needs_the_company_said(api):
    cid = company(api)
    call(api, "/api/cad/profile", {"company": cid}, VAL)
    assert call(api, "/api/cad/profile", {}, VAL)[0] == 400
    assert person(api, "Val")["company"] == cid


def test_app_roles_are_the_admins_and_each_persons_own(api):
    admin(api, action="assign", id=api.ids["Jordan"], app_role="officer", rank="captain")
    admin(api, action="assign", id=api.ids["Val"], app_role="chauffeur")

    def roles(email):
        return {p["name"]: p["app_role"] for p in get(api, "/api/cad/settings", email)[1]["operators"] if "app_role" in p}

    def audited(email):
        return " ".join(f"{r['old']}{r['new']}" for r in get(api, "/api/cad/settings/audit", email)[1]["audit"])

    for email in (CASEY, AMY):
        assert len(roles(email)) == 5 and roles(email)["Jordan"] == "officer" and "officer" in audited(email)
    assert roles(VAL) == {"Val": "chauffeur"} and "officer" not in audited(VAL) and "chauffeur" in audited(VAL)
    assert roles(JORDAN) == {"Jordan": "officer"} and "chauffeur" not in audited(JORDAN)
    assert roles(DEE) == {"Dee": "firefighter"}
    seen = {p["name"]: p for p in get(api, "/api/cad/settings", VAL)[1]["operators"]}
    assert seen["Jordan"]["rank"] == "captain"


def test_the_app_role_check_denies_by_default():
    for role in (*rbac.APP_MAY, "", "chief", None):
        assert rbac.app_allows({"active": True, "app_role": role}, "member")
        assert not rbac.app_allows({"active": False, "app_role": role}, "member")
        assert not rbac.app_allows({"active": True, "app_role": role}, "mark_a_call")
    assert rbac.app_allows({"active": True, "app_role": "probationary"}, "member")    # a role the admins added
    assert not rbac.app_allows({"active": True, "app_role": "probationary"}, "mark_a_call")
    assert not set(rbac.APP_MAY) & set(rbac.ROLES)
    assert [r["id"] for r in profiles.DEFAULTS["app_roles"]] == list(rbac.APP_MAY)


def test_the_columns_are_added_to_an_older_file(tmp_path):
    path = tmp_path / "cad.sqlite"
    Store(path).db.close()
    db = sqlite3.connect(path)
    for col in ("company", "rank", "quals", "app_role"):
        db.execute(f"ALTER TABLE operators DROP COLUMN {col}")
    db.commit()
    db.close()
    for _ in range(2):                                   # safe to run again
        store = Store(path)
        assert {"company", "rank", "quals", "app_role"} <= {r["name"] for r in store.db.execute("PRAGMA table_info(operators)")}
        assert not [m for m in store.migrated if "operators" in m]       # (that would refill the run cards)
        store.db.close()


def roles(api):
    return api.cad.settings.profile_lists()["app_roles"]


def test_the_admins_keep_the_app_roles_and_ids_stay(api):
    assert [r["name"] for r in roles(api)] == ["Firefighter", "Chauffeur", "Officer"]
    assert admin(api, VAL, action="add", list="app_roles", name="Probationary")[0] == 403
    assert admin(api, AMY, action="add", list="app_roles", name="Probationary")[0] == 200
    assert admin(api, AMY, action="edit", list="app_roles", id="chauffeur", name="Driver")[0] == 200
    assert admin(api, AMY, action="move", list="app_roles", id="added-probationary", up=True)[0] == 200
    assert [(r["id"], r["name"]) for r in roles(api)] == [
        ("firefighter", "Firefighter"), ("chauffeur", "Driver"), ("added-probationary", "Probationary"), ("officer", "Officer")]
    assert admin(api, AMY, action="assign", id=api.ids["Jordan"], app_role="added-probationary")[0] == 200
    mine = get(api, "/api/cad/profile", JORDAN)[1]
    assert (mine["app_role"], mine["app_role_name"]) == ("added-probationary", "Probationary")
    log = api.cad.store.q("SELECT key FROM settings_audit WHERE key = 'app_roles/added-probationary'")
    assert log


def test_removing_an_app_role_puts_its_people_on_the_default(api):
    admin(api, action="add", list="app_roles", name="Probationary")
    admin(api, action="edit", list="quals", id="ecc", suggest="added-probationary")
    admin(api, action="assign", id=api.ids["Jordan"], app_role="added-probationary")
    assert admin(api, action="remove", list="app_roles", id="firefighter")[0] == 400       # the default stays
    assert admin(api, action="remove", list="app_roles", id="added-probationary")[0] == 200
    assert person(api, "Jordan")["app_role"] == "firefighter"
    assert api.cad.settings.profile_lists()["quals"][0]["suggest"] == ""


def test_an_added_roles_id_is_one_no_code_lists(api):
    admin(api, action="remove", list="app_roles", id="officer")
    assert api.cad.settings.profile_lists()["ranks"][0]["suggest"] == ""
    for name_ in ("Officer", "Chief", "!!", "??"):
        assert admin(api, action="add", list="app_roles", name=name_)[0] == 200
    assert [r["id"] for r in roles(api)][-4:] == ["added-officer", "added-chief", "added-item", "added-item-2"]
    assert not any(k.startswith(profiles.ADDED_ROLE) for k in rbac.APP_MAY)


def test_an_app_admin_cannot_remove_the_app_role_a_platform_admin_has(api):
    admin(api, action="assign", id=api.ids["Casey"], app_role="officer")
    assert admin(api, AMY, action="remove", list="app_roles", id="officer")[0] == 403
    assert admin(api, action="remove", list="app_roles", id="officer")[0] == 200


def test_drivers_and_suggestions_start_as_before_and_are_the_admins(api):
    have = api.cad.settings.profile_lists()
    assert [(r["id"], r["suggest"]) for r in have["ranks"]] == [(r, "officer") for r in (
        "chief", "assistant-chief", "captain", "lieutenant")]
    assert [(q["driver"], q["suggest"]) for q in have["quals"]] == [(True, "chauffeur")] * 3
    assert admin(api, action="edit", list="quals", id="ecc", driver=False, suggest="")[0] == 200
    assert admin(api, action="add", list="quals", short="BOAT", name="Boat Chauffeur", driver=True)[0] == 200
    assert admin(api, action="add", list="ranks", short="SGT", name="Sergeant")[0] == 200
    have = api.cad.settings.profile_lists()
    assert [q["driver"] for q in have["quals"]] == [False, True, True, True]
    assert have["quals"][-1]["suggest"] == have["ranks"][-1]["suggest"] == ""
    assert admin(api, action="edit", list="quals", id="ecc", suggest="nobody")[0] == 400
    assert admin(api, action="edit", list="quals", id="ecc", driver="yes")[0] == 400


def test_what_others_see_of_a_title_is_its_names_only(api):
    have = api.cad.settings.profile_lists()
    got = profiles.person_fields({"rank": "captain", "quals": "ecc"}, have, set())
    assert set(got["rank"]) == set(got["quals"][0]) == {"id", "short", "name"}


def test_the_audit_log_shows_others_nothing_of_an_app_role_not_even_that_it_changed(api):
    admin(api, action="add", list="app_roles", name="Probationary")
    admin(api, action="assign", id=api.ids["Jordan"], app_role="added-probationary")
    admin(api, action="assign", id=api.ids["Val"], app_role="chauffeur", rank="captain")
    admin(api, action="remove", list="app_roles", id="added-probationary")

    def rows(email):
        return [(r["key"], r["old"], r["new"]) for r in get(api, "/api/cad/settings/audit", email)[1]["audit"]
                if r["section"] == "users" and r["key"] in ("Jordan", "Val")]

    of = lambda email, name_: [(old, new) for k, old, new in rows(email) if k == name_]
    assert sum("app_role" in new for _, new in of(AMY, "Jordan")) == 2                    # given, then taken away
    assert len(of(VAL, "Jordan")) == len(of(AMY, "Jordan")) - 2                           # neither row for another
    assert ("{}", "{}") not in of(VAL, "Jordan") and any("app_role" in new for _, new in of(VAL, "Val"))    # own: whole
    assert any("captain" in new for _, new in of(JORDAN, "Val"))                          # the rank stays
    assert all("app_role" not in old + new for old, new in of(JORDAN, "Val"))


@pytest.mark.parametrize("first", ["list", "person"])
def test_two_writes_at_once_lose_neither(api, monkeypatch, first):
    """The first is held between its read and its write; the second waits for it."""
    admin(api, action="add", list="app_roles", name="Probationary")
    s = api.cad.settings
    reading, go = threading.Event(), threading.Event()
    real = profiles.stored if first == "person" else profiles.new_id

    def slow(*args):
        monkeypatch.undo()
        out = real(*args)
        reading.set()
        go.wait(5)
        return out

    monkeypatch.setattr(mapview, "load_firehouses", lambda *a: HOUSES)
    jordan = api.ids["Jordan"]
    if first == "person":
        a = {"action": "assign", "id": jordan, "app_role": "added-probationary"}
        b = {"action": "remove", "list": "app_roles", "id": "added-probationary"}
        monkeypatch.setattr(profiles, "stored", slow)
    else:
        a = {"action": "add", "list": "quals", "short": "ONE", "name": "One"}
        b = {"action": "add", "list": "quals", "short": "TWO", "name": "Two"}
        monkeypatch.setattr(profiles, "new_id", slow)
    one = threading.Thread(target=s.post, args=("profiles", a))
    two = threading.Thread(target=s.post, args=("profiles", b))
    one.start()
    assert reading.wait(5)
    two.start()
    two.join(0.3)
    assert two.is_alive()
    go.set()
    one.join(5)
    two.join(5)
    if first == "person":
        assert s.store.one("SELECT app_role FROM operators WHERE id = ?", (jordan,))["app_role"] == ""
    else:
        assert [q["short"] for q in s.profile_lists()["quals"]][-2:] == ["ONE", "TWO"]


def test_one_qualification_at_a_time_is_applied_to_what_is_stored(api):
    jordan = api.ids["Jordan"]
    quals = lambda: person(api, "Jordan")["quals"]
    assert admin(api, action="assign", id=jordan, add_qual="lcc")[0] == 200
    assert admin(api, AMY, action="assign", id=jordan, add_qual="ecc")[0] == 200      # another admin's page
    assert quals() == ["ecc", "lcc"]
    assert admin(api, action="assign", id=jordan, remove_qual="lcc")[0] == 200
    assert quals() == ["ecc"]
    assert admin(api, action="assign", id=jordan, add_qual="nobody")[0] == 400
    assert admin(api, VAL, action="assign", id=jordan, add_qual="rcc")[0] == 403
    assert quals() == ["ecc"]


# -- primary unit (#1438): the unit shown with a person's name -------------------------------------------------

def units_of(api, *codes):
    for code, kind in (("E99", "engine"), ("L99", "ladder"), ("9001", "chief"), ("DPT999", "other"), ("EXAMPLE-G", "agency")):
        if not codes or code in codes:
            api.cad.settings.post("units", {"action": "add", "code": code, "unit": {"kind": kind}, "operator": "Casey"})


def shown(api, name):
    return CadPeople(api.cad.store, api.cad).active()[str(api.ids[name])].get("primary_unit")


def tie(api, name, unit):
    api.cad.settings.post("rig_location", {"action": "tie", "id": api.ids[name], "unit": unit, "operator": "Casey"})


def test_an_admin_sets_a_primary_unit_which_many_may_share(api):
    units_of(api)
    for who in ("Jordan", "Val"):
        assert admin(api, AMY, action="assign", id=api.ids[who], primary_unit="E99")[0] == 200
    assert (shown(api, "Jordan"), shown(api, "Val"), shown(api, "Amy")) == ("E99", "E99", None)
    assert admin(api, action="assign", id=api.ids["Jordan"], primary_unit="9001")[0] == 200
    assert person(api, "Jordan")["primary_unit"] == "9001"
    row = next(r for r in api.cad.settings.audit_log("users") if "9001" in r["new"])
    assert (row["key"], json.loads(row["old"]), json.loads(row["new"])) == (
        "Jordan", {"primary_unit": "E99"}, {"primary_unit": "9001"})
    assert admin(api, action="assign", id=api.ids["Jordan"], primary_unit="")[0] == 200
    assert shown(api, "Jordan") is None
    for no in ("NOPE", "DPT999", "EXAMPLE-G", 9):
        assert admin(api, action="assign", id=api.ids["Jordan"], primary_unit=no)[0] == 400, no
    assert get(api, "/api/cad/settings", CASEY)[1]["profiles"]["units"].count("9001") == 1


def test_only_admins_set_a_primary_unit_never_the_person(api):
    units_of(api)
    assert admin(api, JORDAN, action="assign", id=api.ids["Jordan"], primary_unit="E99")[0] == 403
    assert admin(api, AMY, action="assign", id=api.ids["Casey"], primary_unit="E99")[0] == 403
    assert call(api, "/api/cad/profile", {"company": "", "primary_unit": "E99"}, VAL)[0] == 400


def test_the_tied_unit_shows_until_one_is_set_by_hand(api):
    units_of(api)
    tie(api, "Jordan", "L99")
    assert shown(api, "Jordan") == "L99" and person(api, "Jordan")["shown_unit"] == "L99"
    assert person(api, "Jordan")["primary_unit"] == ""             # not set twice, and nothing stored
    admin(api, action="assign", id=api.ids["Jordan"], primary_unit="E99")
    assert shown(api, "Jordan") == "E99" and person(api, "Jordan")["shown_unit"] == "E99"
    assert api.cad.rigs.unit_of(JORDAN) == "L99"                   # the tie is not touched


def test_setting_one_ties_nothing(api):
    units_of(api)
    admin(api, action="assign", id=api.ids["Jordan"], primary_unit="E99")
    assert api.cad.rigs.unit_of(JORDAN) is None
    assert CadRigs(api.cad).asked(str(api.ids["Jordan"])) == (False, None)


def test_a_retired_unit_is_kept_and_not_shown_a_deleted_one_comes_off(api):
    units_of(api)
    admin(api, action="assign", id=api.ids["Jordan"], primary_unit="E99")
    admin(api, action="assign", id=api.ids["Val"], primary_unit="L99")
    op = {"operator": "Casey"}
    api.cad.settings.post("units", {"action": "retire", "code": "E99", **op})
    assert shown(api, "Jordan") is None and person(api, "Jordan")["primary_unit"] == "E99"
    assert admin(api, action="assign", id=api.ids["Jordan"], rank="captain")[0] == 200      # kept through another save
    api.cad.settings.post("units", {"action": "restore", "code": "E99", **op})
    assert shown(api, "Jordan") == "E99"
    api.cad.settings.post("units", {"action": "delete", "code": "L99", **op})
    assert person(api, "Val")["primary_unit"] == ""
    assert any(r["key"] == "Val" and "L99" in r["old"] for r in api.cad.settings.audit_log("users"))


def test_the_unit_follows_the_titles_gate(api):
    units_of(api)
    tie(api, "Jordan", "L99")
    admin(api, action="assign", id=api.ids["Val"], primary_unit="E99")
    api.cad.profiles = False
    assert shown(api, "Jordan") is None and shown(api, "Val") is None


def test_it_is_on_ones_own_profile_and_who_the_page_is(api):
    units_of(api)
    admin(api, action="assign", id=api.ids["Val"], primary_unit="E99", rank="lieutenant", quals=["ecc"])
    assert api.cad.settings.app_profile(VAL)["person"]["primary_unit"] == "E99"
    assert get(api, "/api/cad/profile", VAL)[1]["primary_unit"] == "E99"
    before = api.cad._users_rev()
    got = get(api, "/api/cad/whoami", VAL)[1]["titles"]
    assert got["primary_unit"] == "E99" and got["rank"]["short"] == "LT" and [q["short"] for q in got["quals"]] == ["ECC"]
    admin(api, action="assign", id=api.ids["Val"], primary_unit="L99")
    assert api.cad._users_rev() != before                           # the page asks again who it is


# -- the company's rigs (#1438): what a member's unit is --------------------------------------------------------

def rigs_of(api, cid):
    return next(c for c in api.cad.settings.profile_lists()["companies"] if c["id"] == cid)["rigs"]


def rig(api, cid, action, code, email=CASEY, **kw):
    return admin(api, email, action=action, list="companies", id=cid, rig=code, **kw)


def engine_co(api, *codes, name="Example Engine Co."):
    units_of(api)
    if "E98" in codes:
        api.cad.settings.post("units", {"action": "add", "code": "E98", "unit": {"kind": "engine"}, "operator": "Casey"})
    cid = company(api, name)
    for code in codes:
        assert rig(api, cid, "add_rig", code)[0] == 200
    return cid


def status(api, code, st):
    uid = next(u["id"] for u in api.cad.store.units() if u["name"] == code)
    api.cad.store.set_unit_status(uid, st, "Casey", by=PERSON)


def test_an_admin_orders_a_companys_rigs_audited_old_and_new(api):
    cid = engine_co(api)
    assert rigs_of(api, cid) == []                                            # empty until filled in
    for code in ("E99", "L99", "E99"):
        assert rig(api, cid, "add_rig", code, AMY)[0] == 200
    assert rigs_of(api, cid) == ["E99", "L99"]
    assert rig(api, cid, "move_rig", "L99", up=True)[0] == 200 and rigs_of(api, cid) == ["L99", "E99"]
    last = api.cad.settings.audit_log("users")[0]
    assert (json.loads(last["old"])["rigs"], json.loads(last["new"])["rigs"]) == (["E99", "L99"], ["L99", "E99"])
    n = len(api.cad.settings.audit_log("users"))
    assert rig(api, cid, "move_rig", "L99", up=True)[0] == 200 and len(api.cad.settings.audit_log("users")) == n
    assert rig(api, cid, "remove_rig", "L99")[0] == 200 and rigs_of(api, cid) == ["E99"]
    for no in ("9001", "DPT999", "EXAMPLE-G", "NOPE"):
        assert rig(api, cid, "add_rig", no)[0] == 400, no
    for email in (JORDAN, VAL):
        assert rig(api, cid, "add_rig", "L99", email)[0] == 403
    assert admin(api, action="edit", list="companies", id=cid, name="Example Hose Co.")[0] == 200
    assert rigs_of(api, cid) == ["E99"]


def test_one_admins_change_leaves_anothers_to_another_company(api):
    a, b = engine_co(api), company(api, "Example Ladder Co.")
    rig(api, a, "add_rig", "E99", CASEY)
    rig(api, b, "add_rig", "L99", AMY)
    rig(api, b, "add_rig", "E99", AMY)                                        # two companies may share one
    assert (rigs_of(api, a), rigs_of(api, b)) == (["E99"], ["L99", "E99"])


def test_the_company_gives_the_first_rig_not_out_of_service(api):
    cid = engine_co(api, "E99", "E98")
    admin(api, action="assign", id=api.ids["Jordan"], company=cid, primary_unit="L99")
    assert shown(api, "Jordan") == "E99"
    assert person(api, "Jordan")["primary_unit"] == "L99"                     # kept, not used
    assert (person(api, "Jordan")["shown_unit"], person(api, "Jordan")["company_unit"]) == ("E99", "E99")
    before, n = api.cad._users_rev(), len(api.cad.settings.audit_log("users"))
    status(api, "E99", "UNMANNED")
    assert shown(api, "Jordan") == "E99"                                      # unmanned: its members would man it
    status(api, "E99", "OS")
    assert shown(api, "Jordan") == "E98" and api.cad._users_rev() != before
    assert get(api, "/api/cad/profile", JORDAN)[1]["primary_unit"] == "E98"
    status(api, "E98", "UNMANNED")
    assert shown(api, "Jordan") == "E98"
    status(api, "E98", "OS")
    assert shown(api, "Jordan") == "E99"                                      # all out: the first
    status(api, "E99", "AV")
    status(api, "E98", "AV")
    assert shown(api, "Jordan") == "E99"
    assert len(api.cad.settings.audit_log("users")) == n                      # no write or line for the person


def test_without_a_company_rig_the_set_unit_then_the_tie(api):
    cid = company(api)                                                        # a company with no rigs
    units_of(api)
    jordan = api.ids["Jordan"]
    admin(api, action="assign", id=jordan, company=cid)
    tie(api, "Jordan", "L99")
    assert shown(api, "Jordan") == "L99"                                      # d: any other tie
    admin(api, action="assign", id=jordan, primary_unit="E99")
    assert shown(api, "Jordan") == "E99"                                      # c: set for them
    rig(api, cid, "add_rig", "L99")
    assert shown(api, "Jordan") == "L99"                                      # b before c


def test_a_chiefs_car_goes_before_the_company(api):
    cid = engine_co(api, "E99")
    jordan = api.ids["Jordan"]
    admin(api, action="assign", id=jordan, company=cid)
    tie(api, "Jordan", "9001")
    assert shown(api, "Jordan") == "9001"
    tie(api, "Jordan", "L99")
    assert shown(api, "Jordan") == "E99"                                      # an ordinary tie is last
    admin(api, action="assign", id=jordan, primary_unit="9001")
    assert shown(api, "Jordan") == "9001"


def test_one_chiefs_car_is_set_for_one_person(api):
    units_of(api)
    casey, jordan = api.ids["Casey"], api.ids["Jordan"]
    tie(api, "Jordan", "9001")                                                # a tie doesn't block
    assert admin(api, action="assign", id=casey, primary_unit="9001")[0] == 200
    code, out = admin(api, action="assign", id=jordan, primary_unit="9001")
    assert code == 400 and out["error"] == "9001 is Casey's"
    assert admin(api, action="assign", id=casey, primary_unit="9001")[0] == 200   # their own, again
    for who in (casey, jordan):                                               # any other unit is shared
        assert admin(api, action="assign", id=api.ids["Val"], primary_unit="E99")[0] == 200
        assert admin(api, action="assign", id=who, primary_unit="")[0] == 200
    assert admin(api, action="assign", id=casey, primary_unit="9001")[0] == 200
    api.cad.settings.post("users", {"action": "deactivate", "id": casey, "operator": "Amy"})
    assert admin(api, action="assign", id=jordan, primary_unit="9001")[0] == 200  # nobody active has it


def test_a_retired_rig_stays_on_the_list_a_deleted_one_comes_off(api):
    cid = engine_co(api, "E99", "E98")
    admin(api, action="assign", id=api.ids["Jordan"], company=cid)
    op = {"operator": "Casey"}
    api.cad.settings.post("units", {"action": "retire", "code": "E99", **op})
    assert rigs_of(api, cid) == ["E99", "E98"] and shown(api, "Jordan") == "E98"
    api.cad.settings.post("units", {"action": "restore", "code": "E99", **op})
    assert shown(api, "Jordan") == "E99"
    api.cad.settings.post("units", {"action": "delete", "code": "E99", **op})
    assert rigs_of(api, cid) == ["E98"] and shown(api, "Jordan") == "E98"
    last = [r for r in api.cad.settings.audit_log("users") if r["key"] == f"companies/{cid}"][0]
    assert json.loads(last["old"])["rigs"] == ["E99", "E98"] and json.loads(last["new"])["rigs"] == ["E98"]


def test_many_people_are_two_reads(api, monkeypatch):
    cid = engine_co(api, "E99")
    for who in ("Jordan", "Val"):
        admin(api, action="assign", id=api.ids[who], company=cid)
    have, reads, q = api.cad.settings.profile_lists(), [], api.cad.store.q
    monkeypatch.setattr(api.cad.store, "q", lambda *a: reads.append(a) or q(*a))
    got = profiles.primary_units(api.cad.store, have["companies"])
    assert got == {api.ids["Jordan"]: "E99", api.ids["Val"]: "E99"} and len(reads) == 2
