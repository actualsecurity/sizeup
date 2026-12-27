"""The names beside the codes (#1440, docs/mobile-api.md section 10.1): what Settings calls a type, a subtype, a
disposition, a received-via value and a unit status, as the lists are now, so that the app needs no list of its own."""
from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1.serialize import incident_summary, unit
from tests import openapi_spec as oas
from tests.test_api_v1_changes import Rig, _a_voice_that_takes_no_time  # noqa: F401  (autouse)
from tests.test_api_v1_reads import conforms, get, seed, v1_for
from tests.test_cad import uid
from tests.test_settings import post

NEW = {"type_name", "subtype_name", "disposition_name", "received_via_name", "status_name", "status_role"}


@pytest.fixture
def cad(tmp_path):
    c, ids = seed(tmp_path)
    c.ids = ids
    return c


def set_call(cad, iid, **kw):
    with cad.store.tx() as db:
        db.execute(f"UPDATE incidents SET {', '.join(k + ' = ?' for k in kw)} WHERE id = ?", (*kw.values(), iid))


def the_call(v1, iid, path="/api/v1/incidents"):
    v1.reads.lists_changed()                                 # (past the lists' one-second rebuild floor)
    status, body, _ = get(v1, path)
    assert status == 200
    return next(i for i in body["items" if path == "/api/v1/incidents" else "incidents"] if i["id"] == str(iid))


def listed(cad, section, code, action="add", **item):
    post(cad, section, action=action, code=code, **({"item": item} if item else {}))


def test_the_names_are_on_every_shape_of_a_call(cad):
    v1, iid = v1_for(cad), cad.ids[0]
    listed(cad, "dispositions", "EXAMPLED", name="Example outcome")
    set_call(cad, iid, subtype="CO-RESD", disposition="EXAMPLED", received_via=cad.lists.received_via[0]["code"])
    for got in (the_call(v1, iid), the_call(v1, iid, "/api/v1/snapshot"), get(v1, f"/api/v1/incidents/{iid}")[1]):
        assert got["type_name"] == "Structure fire" and got["disposition_name"] == "Example outcome"
        assert got["subtype_name"] == cad.lists.name("event_subtypes", "CO-RESD") != "CO-RESD"
        assert got["received_via_name"] == cad.lists.name("received_via", got["received_via"])
        on = got["units"][0]
        assert (on["status_name"], on["status_role"]) == ("Dispatched", "dispatched")
    conforms(get(v1, f"/api/v1/incidents/{iid}")[1], "GET", "/api/v1/incidents/{id}")


def test_added_renamed_retired_and_without_a_name(cad):
    v1, iid = v1_for(cad), cad.ids[0]
    listed(cad, "event_types", "SAMPLE", name="Sample call", color="#112233")
    set_call(cad, iid, type="SAMPLE")
    first = the_call(v1, iid)
    assert first["type_name"] == "Sample call"
    listed(cad, "event_types", "SAMPLE", "edit", name="Sample call, renamed")
    second = the_call(v1, iid)
    assert second["type_name"] == "Sample call, renamed" and second["rev"] != first["rev"]
    listed(cad, "event_types", "SAMPLE", "retire")
    assert the_call(v1, iid)["type_name"] == "Sample call, renamed"
    set_call(cad, iid, type="NOTLISTED", subtype="", disposition="")
    got = the_call(v1, iid)
    assert got["type"] == "NOTLISTED" and not {"type_name", "subtype_name", "disposition_name"} & set(got)


def test_a_units_status_as_settings_words_it(cad):
    v1 = v1_for(cad)
    listed(cad, "unit_statuses", "AK", "edit", name="Got it")
    post_ak = uid(cad, "E60")
    with cad.store.tx() as db:
        db.execute("UPDATE units SET status = 'AK' WHERE id = ?", (post_ak,))
    v1.reads.lists_changed()
    units = {u["name"]: u for u in get(v1, "/api/v1/units")[1]["items"]}
    assert (units["E60"]["status_name"], units["E60"]["status_role"]) == ("Got it", "")       # no role is said
    assert units["L31"]["status_role"] == "dispatched"
    on = {a["name"]: a for a in the_call(v1, cad.ids[0])["units"]}
    assert (on["E60"]["status_name"], on["E60"]["status_role"]) == ("Got it", "")
    odd = unit({"id": 1, "name": "E60", "status": "ZZ"}, cad.lists)
    assert "status_role" not in odd and odd["status_name"] == "ZZ"                        # (the name as it always was)
    gone = incident_summary({"id": 1, "assignments": [{"unit_id": 1, "name": "E60", "status": "ZZ"}]}, cad.lists)
    assert not NEW & set(gone["units"][0])


def test_nothing_else_of_the_answer_moved(cad):
    def without(v):
        if isinstance(v, dict):
            return {k: without(x) for k, x in v.items() if k not in NEW}
        return [without(x) for x in v] if isinstance(v, list) else v
    for row in cad.store.incidents_lean():
        with_names = incident_summary(row, cad.lists)
        assert without(with_names) == without(incident_summary(row)) and NEW & set(with_names)


def test_earlier_calls_at_the_building_are_named(cad):
    listed(cad, "dispositions", "EXAMPLED", name="Example outcome")
    set_call(cad, cad.ids[0], disposition="EXAMPLED", status="closed", closed_at=cad.clock())
    cad.clock.t += 3600
    again = cad.create({"type": "STRU", "address": "100 Example Ave", "lat": 41.009, "lon": -73.66, "operator": "Casey"})
    status, got, _ = get(v1_for(cad), f"/api/v1/incidents/{again['id']}/size-up")
    assert status == 200 and got["history"]["recent"]
    past = got["history"]["recent"][0]
    assert (past["type_name"], past["disposition_name"]) == ("Structure fire", "Example outcome")
    assert got["history"]["past_year"]["by_type"][0]["type_name"] == "Structure fire"
    conforms(got, "GET", "/api/v1/incidents/{id}/size-up")


def test_an_edit_reaches_open_screens_as_changes_to_what_it_renamed(tmp_path):
    rig = Rig(tmp_path)
    try:
        inc = rig.incident()
        rig.settle()
        listed(rig.cad, "event_types", "STRU", "edit", name="Building fire")
        assert [(c.kind, c.id) for c in rig.settle()] == [("incident", str(inc["id"]))]
        listed(rig.cad, "dispositions", "EXAMPLED", name="Example outcome")     # nothing listed has it
        assert rig.settle() == []
        listed(rig.cad, "unit_statuses", "DP", "edit", name="Sent")
        told = {(c.kind, c.id) for c in rig.settle()}
        assert told == {("incident", str(inc["id"])), ("unit", str(uid(rig.cad, "E63")))}
    finally:
        rig.close()


def test_the_spec_has_them_as_optional():
    schemas = oas.spec()
    errs = Draft202012Validator(oas.response_schema(schemas, "GET", "/api/v1/units", 200))
    u = {"id": "1", "name": "E60", "status": "AQ", "status_role": 3}
    assert any("status_role" in list(e.path) for e in errs.iter_errors({"items": [u]}))
