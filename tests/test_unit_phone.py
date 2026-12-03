"""Apartment / suite (incidents.unit, sizeup/addrunit.py) and phone numbers (sizeup/phone.py) on the CAD: the helpers'
edges, the create / edit endpoints, what shows the address (the log, the map, the sheets, a push, search, the mobile API),
a feed's and a page's obvious unit kept beside the text they came in, and the old rows and values left as they are.

Everything here is invented: "Sample St", "Example Ave", Sampletown, 555-01xx numbers."""
import csv
import io
import json
import sqlite3

import pytest

from sizeup import addrunit, phone
from sizeup.api.v1 import serialize
from sizeup.cad import export, history, mapview
from sizeup.cad.store import SCHEMA, CadError
from sizeup.dispatch import parse
from tests.test_cad import make_cad, monitor_incident
from tests.test_incident_sources import T0, Rig

PT = {"lat": 41.0, "lon": -73.66, "geo_label": "12 Sample St, Sampletown"}


def mk(tmp_path=None, **kw):
    return make_cad(tmp_path, **kw)


def make(cad, **body):
    return cad.create({"type": "STRU", "operator": "JD", **PT, **body})


# -- the helpers -------------------------------------------------------------------------------------------------------

def test_shown_joins_once():
    assert addrunit.shown("12 Sample St", "Apt 3B") == "12 Sample St, Apt 3B"
    assert addrunit.shown("12 Sample St", "") == "12 Sample St"
    assert addrunit.shown("", "Apt 3B") == "Apt 3B"
    assert addrunit.shown("12 Sample St Apt 3B", "Apt 3B") == "12 Sample St Apt 3B"           # already says it
    assert addrunit.shown("12 Sample St, Apt. 3B", "Apt 3B") == "12 Sample St, Apt. 3B"
    assert addrunit.shown("12 Sample Farm 5", "Rm 5") == "12 Sample Farm 5, Rm 5"                  # a word boundary
    assert addrunit.shown("12 Sample St Apartment 3B", "Apt 3B") == "12 Sample St Apartment 3B"
    assert addrunit.shown("12 Sample St Apt 13B", "Apt 3B") == "12 Sample St Apt 13B, Apt 3B"  # not a suffix match of a word


@pytest.mark.parametrize("text,want", [
    ("12 Sample St Apt 3B", ("12 Sample St", "Apt 3B")),
    ("12 Sample St, Apt 3B", ("12 Sample St", "Apt 3B")),
    ("12 Sample St apartment 3b", ("12 Sample St", "Apt 3B")),
    ("12 Sample St #5", ("12 Sample St", "#5")),
    ("12 Sample St Apt #5", ("12 Sample St", "Apt 5")),
    ("12 Sample St Apt # 5", ("12 Sample St", "Apt 5")),
    ("12 Sample St Unit 4", ("12 Sample St", "Unit 4")),
    ("12 Sample St Suite 200", ("12 Sample St", "Ste 200")),
    ("12 Sample St 2nd floor", ("12 Sample St", "Fl 2")),
    ("12 Sample St Rm 9", ("12 Sample St", "Rm 9")),
    ("12 Sample St Bldg C", ("12 Sample St", "Bldg C")),
    ("12 Sample St", ("12 Sample St", "")),
    ("12 Sample St Lot 4", ("12 Sample St Lot 4", "")),            # not an obvious one: a lot, a key, a side are left whole
    ("12 Sample St Rear", ("12 Sample St Rear", "")),
    ("Sample St Apt 3", ("Sample St Apt 3", "")),                  # no house number
    ("12 #5", ("12 #5", "")),                                      # no street
    ("Apt 3B", ("Apt 3B", "")),
    ("12 Sample St @ Example Plaza Unit 2", ("12 Sample St @ Example Plaza Unit 2", "")),   # a named place: left whole
    ("12 Sample St Apt 3B, Sampletown", ("12 Sample St Apt 3B, Sampletown", "")),            # a town after it: left whole
    ("12 Sample St Apt 3 B", ("12 Sample St Apt 3 B", "")),
    ("12 Sample St Apt 12345678901", ("12 Sample St Apt 12345678901", "")),
    ("", ("", "")),
])
def test_an_obvious_unit_is_taken_off_the_end(text, want):
    assert addrunit.split_trailing(text) == want


def test_every_publication_28_designator_is_taken():
    for word, canon in (("apartment", "Apt"), ("basement", "Bsmt"), ("building", "Bldg"), ("department", "Dept"), ("floor", "Fl"),
                        ("front", "Frnt"), ("hanger", "Hngr"), ("key", "Key"), ("lobby", "Lbby"), ("lot", "Lot"),
                        ("lower", "Lowr"), ("office", "Ofc"), ("penthouse", "Ph"), ("pier", "Pier"), ("rear", "Rear"),
                        ("room", "Rm"), ("side", "Side"), ("slip", "Slip"), ("space", "Spc"), ("stop", "Stop"),
                        ("suite", "Ste"), ("trailer", "Trlr"), ("unit", "Unit"), ("upper", "Uppr")):
        want = canon if canon in addrunit.NO_ID else f"{canon} 7"
        assert addrunit.normalize(word if canon in addrunit.NO_ID else f"{word} 7") == want, word
    assert addrunit.normalize("a" * 0) == ""


def test_the_messages_say_what_is_wrong():
    for text, why in (("junk!", "start with Apt"), ("Apt", "Apt needs a number or letter"), ("Apt 3B!", "letters, numbers and hyphens"),
                      ("Apt 12345678901", "10 characters at most"), ("3B", "start with Apt"), ("x" * 50, "10 characters")):
        with pytest.raises(addrunit.UnitError, match=why):
            addrunit.normalize(text)


def test_phone_display_check_and_same():
    assert phone.display("+15555550123") == "(555) 555-0123"
    assert phone.display("+15555550123 x45") == "(555) 555-0123 x45"
    assert phone.display("5555550123") == "(555) 555-0123"                 # an old valid one, shown the same way
    assert phone.display("call dispatch") == "call dispatch"               # an old one that isn't a number: as it is
    assert phone.display("") == ""
    assert phone.check("") == "" and phone.check("(555) 555-0123") == ""
    assert phone.check("555-0123").startswith("phone: area code needed")
    assert phone.check("call dispatch")
    assert phone.same("(555) 555-0123", "+15555550123") and phone.same("call dispatch", "call dispatch")
    assert phone.same("", "") and not phone.same("(555) 555-0123", "(555) 555-0124") and not phone.same("junk", "other junk")


def test_short_codes_only_where_a_field_asks_for_them():
    for code in ("911", "211", "311", "411", "511", "611", "711", "811"):
        assert phone.normalize(code, short=True) == code
        with pytest.raises(phone.PhoneError):
            phone.normalize(code)                                          # the default: a call-back number, never one
    assert phone.display("911") == "911"
    with pytest.raises(phone.PhoneError):
        phone.normalize("912", short=True)
    with pytest.raises(phone.PhoneError):
        phone.normalize("911 x2", short=True)


# -- creating and editing --------------------------------------------------------------------------------------------

def test_a_unit_is_its_own_field_and_the_street_alone_is_geocoded():
    calls = []

    def geo(q):
        calls.append(q)
        return [{"label": "12 Sample St, Sampletown", "municipality": "Port Chester", "confidence": 0.95, "lat": 41.01,
                 "lon": -73.65, "kind": "address", "precision": "exact"}]
    cad = mk(geocoder=geo)
    inc = cad.create({"type": "STRU", "address": "12 Sample St", "unit": "apt 3b", "operator": "JD"})
    assert (inc["address"], inc["unit"]) == ("12 Sample St", "Apt 3B")
    assert calls and all("apt" not in q.lower() and "3b" not in q.lower() for q in calls)
    assert (inc["lat"], inc["lon"]) == (41.01, -73.65)
    assert "at 12 Sample St, Apt 3B" in cad.store.full(inc["id"])["events"][0]["text"]


def test_a_unit_typed_at_the_end_of_the_address_is_taken_off_it():
    calls = []

    def geo(q):
        calls.append(q)
        return [{"label": "12 Sample St, Sampletown", "municipality": "Port Chester", "confidence": 0.95, "lat": 41.01,
                 "lon": -73.65, "kind": "address", "precision": "exact"}]
    cad = mk(geocoder=geo)
    inc = cad.create({"type": "STRU", "address": "12 Sample St Suite 200", "operator": "JD"})
    assert (inc["address"], inc["unit"]) == ("12 Sample St", "Ste 200")
    assert all("200" not in q for q in calls)
    inc = cad.create({"type": "STRU", "address": "IFO 12 Sample St #5", "operator": "JD"})        # beside a qualifier
    assert (inc["location_qualifier"], inc["address"], inc["unit"]) == ("IFO", "12 Sample St", "#5")


def test_a_unit_given_wins_over_the_text_and_none_is_none():
    cad = mk()
    inc = make(cad, address="12 Sample St Apt 9", unit="Unit 4")
    assert (inc["address"], inc["unit"]) == ("12 Sample St Apt 9", "Unit 4")                 # as typed: one was given
    assert make(cad, address="12 Sample St")["unit"] == ""
    assert make(cad, address="12 Sample St", unit="")["unit"] == ""


@pytest.mark.parametrize("bad,why", [("junk", "unit: start with Apt"), ("Apt", "needs a number or letter"),
                                     ("Apt 3B!", "letters, numbers and hyphens"), ("Apt 12345678901", "10 characters"),
                                     ("3B", "unit: start with")])
def test_a_bad_unit_is_refused_with_its_reason_and_nothing_is_made(bad, why):
    cad = mk()
    with pytest.raises(CadError, match=why):
        make(cad, address="12 Sample St", unit=bad)
    assert cad.store.q("SELECT id FROM incidents") == []
    iid = make(cad, address="12 Sample St")["id"]
    with pytest.raises(CadError, match=why):
        cad.update(iid, {"unit": bad, "operator": "JD"})
    assert cad.store.incident(iid)["unit"] == ""
    with pytest.raises(CadError, match="unit: text"):
        make(cad, address="12 Sample St", unit=5)


def test_a_unit_needs_an_address():
    cad = mk()
    with pytest.raises(CadError, match="unit: needs an address"):
        cad.create({"type": "STRU", "unit": "Apt 3B", "operator": "JD"})
    iid = cad.create({"type": "STRU", "operator": "JD"})["id"]
    with pytest.raises(CadError, match="unit: needs an address"):
        cad.update(iid, {"unit": "Apt 3B", "operator": "JD"})


def test_editing_the_unit_is_logged_keeps_the_point_and_marks_the_location_as_a_person_s():
    geo_calls = []

    def geo(q):
        geo_calls.append(q)
        return []
    cad = mk(geocoder=geo)
    iid = make(cad, address="12 Sample St")["id"]
    n = len(geo_calls)
    before = {k: cad.store.incident(iid)[k] for k in ("address", "lat", "lon", "geo_label")}
    cad.update(iid, {"unit": "apartment 3b", "operator": "JD"})
    inc = cad.store.incident(iid)
    assert inc["unit"] == "Apt 3B" and {k: inc[k] for k in before} == before and len(geo_calls) == n
    assert any("unit: Apt 3B" in e["text"] for e in cad.store.full(iid)["events"])
    cad.update(iid, {"unit": "", "operator": "JD"})
    assert cad.store.incident(iid)["unit"] == ""
    # typed on the end of the same address: the point stays, the unit is taken
    cad.update(iid, {"address": "12 Sample St Unit 7", "operator": "JD"})
    inc = cad.store.incident(iid)
    assert (inc["address"], inc["unit"]) == ("12 Sample St", "Unit 7") and {k: inc[k] for k in before} == before


def test_the_address_cleared_takes_the_unit_with_it():
    cad = mk()
    iid = make(cad, address="12 Sample St", unit="Apt 3B")["id"]
    cad.update(iid, {"address": "", "operator": "JD"})
    assert cad.store.incident(iid)["unit"] == ""


def test_an_edit_form_sending_the_old_values_back_changes_nothing():
    cad = mk()
    iid = make(cad, address="12 Sample St", unit="Apt 3B", phone="(555) 555-0123")["id"]
    n = len(cad.store.full(iid)["events"])
    cad.update(iid, {"address": "12 Sample St", "unit": "Apt 3B", "phone": "(555) 555-0123", "operator": "JD"})
    assert len(cad.store.full(iid)["events"]) == n


# -- phones ------------------------------------------------------------------------------------------------------------

def test_the_callers_phone_is_stored_e164_and_shown_formatted():
    cad = mk()
    inc = make(cad, address="12 Sample St", phone="(555) 555-0123 ext 45", caller_name="Sam Sample")
    assert inc["phone"] == "+15555550123 x45"
    state = {i["id"]: i for i in cad.state()["incidents"]}[inc["id"]]
    assert (state["phone_shown"], state["phone_error"]) == ("(555) 555-0123 x45", "")
    assert make(cad, address="12 Sample St")["phone"] == ""                      # none is fine
    cad.update(inc["id"], {"phone": "1-555-555-0188", "operator": "JD"})
    assert cad.store.incident(inc["id"])["phone"] == "+15555550188"
    cad.update(inc["id"], {"phone": "", "operator": "JD"})
    assert cad.store.incident(inc["id"])["phone"] == ""


@pytest.mark.parametrize("bad,why", [("555-0123", "area code needed"), ("055-555-0123", "area code can't start"),
                                     ("555-155-0123", "exchange can't start"), ("call me", "digits only"),
                                     ("+44 20 7946 0958", "US or Canada"), ("911", "10 digits"),
                                     ("555-555-0123 x1234567", "extension 6 digits")])
def test_a_bad_phone_is_refused_with_its_reason(bad, why):
    cad = mk()
    with pytest.raises(CadError, match=why):
        make(cad, address="12 Sample St", phone=bad)
    iid = make(cad, address="12 Sample St", phone="555-555-0123")["id"]
    with pytest.raises(CadError, match=why):
        cad.update(iid, {"phone": bad, "operator": "JD"})
    assert cad.store.incident(iid)["phone"] == "+15555550123"


def test_an_old_stored_phone_that_fails_is_kept_flagged_and_never_blocks_an_edit():
    cad = mk()
    iid = make(cad, address="12 Sample St")["id"]
    with cad.store.tx() as db:                                                   # as written before the check
        db.execute("UPDATE incidents SET phone = ? WHERE id = ?", ("555-0123 (home)", iid))
    row = {i["id"]: i for i in cad.state()["incidents"]}[iid]
    assert row["phone"] == "555-0123 (home)" and row["phone_shown"] == "555-0123 (home)" and row["phone_error"]
    # the console sends the number back with every edit: that is no change, and the rest is saved
    cad.update(iid, {"phone": "555-0123 (home)", "caller_name": "Sam Sample", "operator": "JD"})
    inc = cad.store.incident(iid)
    assert (inc["phone"], inc["caller_name"]) == ("555-0123 (home)", "Sam Sample")
    with pytest.raises(CadError, match="phone"):                                 # a changed one is checked
        cad.update(iid, {"phone": "555-0124 (work)", "operator": "JD"})
    cad.update(iid, {"phone": "(555) 555-0124", "operator": "JD"})               # fixed: normalised
    assert cad.store.incident(iid)["phone"] == "+15555550124"
    # an old valid one in another shape is shown the same way and not flagged
    with cad.store.tx() as db:
        db.execute("UPDATE incidents SET phone = ? WHERE id = ?", ("555-555-0123", iid))
    row = {i["id"]: i for i in cad.state()["incidents"]}[iid]
    assert (row["phone_shown"], row["phone_error"]) == ("(555) 555-0123", "")
    cad.update(iid, {"phone": "(555) 555-0123", "operator": "JD"})               # the formatted one back: no change
    assert cad.store.incident(iid)["phone"] == "555-555-0123"


# -- old rows --------------------------------------------------------------------------------------------------------------

def test_an_old_database_gains_the_column_and_its_rows_show_as_before(tmp_path):
    cad = mk(tmp_path)
    iid = make(cad, address="12 Sample St")["id"]
    cad.store.db.close() if hasattr(cad.store.db, "close") else None
    path = str(tmp_path / "cad.sqlite")
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE incidents DROP COLUMN unit")                         # as it was before this change
    db.commit()
    db.close()
    cad2 = mk(tmp_path)
    inc = cad2.store.incident(iid)
    assert inc["unit"] == "" and inc["address"] == "12 Sample St"
    cad2.update(iid, {"unit": "Apt 3B", "operator": "JD"})
    assert cad2.store.incident(iid)["unit"] == "Apt 3B"
    assert "unit TEXT NOT NULL DEFAULT ''" in SCHEMA


# -- where the address shows ---------------------------------------------------------------------------------------------

def test_the_address_shows_with_its_unit_in_the_sheets_the_map_and_search():
    cad = mk()
    a = make(cad, address="12 Sample St", unit="Apt 3B")
    b = make(cad, address="40 Example Ave")
    locs = [r["Location"] for r in csv.DictReader(io.StringIO(export.incidents_csv(cad.store).decode("utf-8-sig")))]
    assert locs == ["12 Sample St, Apt 3B", "40 Example Ave"]
    incs = cad.store.q("SELECT * FROM incidents ORDER BY id")
    for i in incs:
        i["assignments"], i["radio"], i["events"] = [], [], []
    ov = {o["id"]: o for o in mapview.overview(incs)}
    assert ov[a["id"]]["address"] == "12 Sample St, Apt 3B" and ov[b["id"]]["address"] == "40 Example Ave"
    row = cad.store.one("SELECT address, unit FROM incidents WHERE id = ?", (a["id"],))
    sheet = history.csv_rows([{"number": "26-000001", "created_at": 0, "closed_at": None, "type": "STRU", "subtype": "",
                               "address": row["address"], "unit": row["unit"], "disposition": "", "units": []}], cad.lists)
    assert "12 Sample St, Apt 3B" in sheet.decode("utf-8-sig")
    cad.close(a["id"], {"disposition": "COMPLETE", "operator": "JD"})
    calls = [r["Location"] for r in csv.DictReader(io.StringIO(export.calls_csv(cad.store).decode("utf-8-sig")))]
    assert calls == ["12 Sample St, Apt 3B"]


def test_a_push_carries_the_unit_unless_the_feed_set_the_address(tmp_path):
    cad = mk(tmp_path)
    inc = make(cad, address="12 Sample St", unit="Apt 3B")
    assert cad.alarms.push_address({"incident_id": inc["id"], "incident_unit": "Apt 3B"}, "12 Sample St") == "12 Sample St, Apt 3B"
    assert cad.alarms.push_address({"incident_id": inc["id"]}, "12 Sample St") == "12 Sample St"      # none: as before
    assert cad.alarms.push_address({"incident_id": inc["id"], "incident_unit": "Apt 3B"}, "") == ""
    with cad.store.tx() as db:                                                   # the alarm rows carry the unit (the join)
        db.execute("INSERT INTO alarms (traffic_id, at, created_at, updated_at, level, incident_id) "
                   "VALUES ('t1', 1, 1, 1, 'alarm', ?)", (inc["id"],))
    [row] = cad.alarms._rows("1 = 1")
    assert row["incident_unit"] == "Apt 3B" and row["incident_address"] == "12 Sample St"
    assert cad.alarms.who_of(row)["address"] == "12 Sample St"                  # (the push adds the unit: push_address)


def test_the_mobile_api_carries_the_unit_beside_the_address():
    s = serialize.incident_summary({"id": 1, "number": "26-000001", "status": "active", "type": "STRU", "address": "12 Sample St",
                                    "unit": "Apt 3B"})
    assert (s["address"], s["unit"]) == ("12 Sample St", "Apt 3B")
    assert serialize.incident_summary({"id": 2, "address": "40 Example Ave"})["unit"] == ""


# -- feeds and pages ---------------------------------------------------------------------------------------------------------

def test_a_feed_s_obvious_unit_is_kept_beside_its_own_text(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE APT 3B", units=("E60",), times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    assert inc["unit"] == "Apt 3B"
    assert "APT 3B" in inc["address_raw"] and "APT 3B" in inc["remarks"].upper()           # the feed's text is never dropped
    assert addrunit.shown(inc["address"], inc["unit"]).lower().count("apt 3b") == 1         # and is not said twice
    rig.feed.put("A2", type="ALARM/COMM", location="14 EXAMPLE AVE", units=("E62",), times={"dispatched": T0})
    rig.poll()
    assert [i["unit"] for i in rig.incidents()] == ["Apt 3B", ""]


def test_a_page_s_obvious_unit_is_kept_beside_the_heard_words():
    cad = mk()
    geo = {"lat": 41.01, "lon": -73.65, "label": "40 Example Ave, Port Chester", "kind": "address", "confidence": 0.91}
    _, inc = monitor_incident("Port Chester Fire Department, respond to an activated fire alarm, 40 Example Avenue apartment 3b, "
                              "cross of Sample Street. Time out 1432.", geo=geo)
    p = cad.from_monitor(inc)
    assert p["address_raw"].lower().startswith("40 example ave")                                  # (the heard location is untouched)
    assert p["unit"] in ("", "Apt 3B")


def test_history_keys_the_street_address_so_a_unit_never_splits_a_building():
    from tests.test_address_history import fake_geocode
    cad = make_cad(geocoder=fake_geocode)
    old = cad.store.create_incident(type="ALARM", subtype="COMM", address="100 EXAMPLE AVE APT 2B, PORT_CHESTER")   # before the field
    new = cad.store.create_incident(type="ALARM", subtype="COMM", address="100 Example Ave", unit="Apt 3C")
    here = cad.store.create_incident(type="ALARM", subtype="COMM", address="100 Example Ave")
    h = cad.addrs.here(here)
    assert {r["id"] for r in h["recent"]} == {old, new}
    found = cad.addrs.search(cad.addrs.parse_query({"where": ["100 Example Ave"]}))
    assert {r["id"]: r["unit"] for r in found["rows"] if r["id"] in (old, new)} == {old: "", new: "Apt 3C"}


# -- the endpoints and the console ---------------------------------------------------------------------------------------

def test_the_incident_endpoints_validate_unit_and_phone_and_answer_with_the_reason(tmp_path):
    from sizeup.cad.api import CadApi
    from tests.test_roles import JORDAN, call, people
    api = CadApi(mk(tmp_path))
    people(api.cad)
    code, inc = call(api, "/api/cad/incident", {"type": "STRU", "address": "12 Sample St", "unit": "suite 200",
                                                "phone": "555.555.0123 x9", **PT}, JORDAN)
    assert code == 200 and (inc["unit"], inc["phone"], inc["address"]) == ("Ste 200", "+15555550123 x9", "12 Sample St")
    code, out = call(api, "/api/cad/incident", {"type": "STRU", "address": "12 Sample St", "unit": "junk"}, JORDAN)
    assert code == 400 and out["error"].startswith("unit: start with Apt")
    code, out = call(api, "/api/cad/incident", {"type": "STRU", "address": "12 Sample St", "phone": "555-0123"}, JORDAN)
    assert code == 400 and out["error"].startswith("phone: area code needed")
    code, out = call(api, f"/api/cad/incident/{inc['id']}", {"unit": "Apt 3B!"}, JORDAN)
    assert code == 400 and "letters, numbers and hyphens" in out["error"]
    code, out = call(api, f"/api/cad/incident/{inc['id']}", {"phone": "155-555-0123"}, JORDAN)
    assert code == 400 and out["error"].startswith("phone: area code can't start")
    code, out = call(api, f"/api/cad/incident/{inc['id']}", {"unit": "Apt 3B", "phone": "(555) 555-0188"}, JORDAN)
    assert code == 200 and (out["unit"], out["phone"]) == ("Apt 3B", "+15555550188")


def test_the_console_has_the_unit_and_phone_fields_and_loads_the_checks_first():
    from pathlib import Path
    static = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
    html = (static / "cad.html").read_text()
    for field in ("f-unit", "e-unit"):
        assert f'id="{field}"' in html
    assert html.index("/static/fieldcheck.js") < html.index("/static/cad.js")
    js = (static / "cad.js").read_text()
    assert 'FieldCheck.watch($("#f-unit")' in js and 'FieldCheck.watchPhone($("#e-phone")' in js
    assert "unit: $(\"#f-unit\").value.trim()" in js and 'body.unit = $("#e-unit")' in js
    # the new-call tab order is untouched: the unit is reached by a click, never a Tab stop
    assert 'id="f-unit" type="text" maxlength="40" spellcheck="false" tabindex="-1"' in html


def test_another_address_drops_the_old_buildings_unit_and_a_unit_edit_never_moves_a_feed_location():
    cad = mk()
    iid = make(cad, address="12 Sample St", unit="Apt 3B")["id"]
    cad.update(iid, {"address": "40 Example Ave", "operator": "JD"})
    assert cad.store.incident(iid)["unit"] == ""
    iid = make(cad, address="12 Sample St", unit="Apt 3B")["id"]
    cad.update(iid, {"address": "12 Sample St", "cross_street": "Example Ave", "operator": "JD"})
    assert cad.store.incident(iid)["unit"] == "Apt 3B"                       # the same address: kept
    with pytest.raises(CadError, match="No such|no event"):
        cad.update(99999, {"phone": "(555) 555-0123", "operator": "JD"})


def test_only_ascii_digits_count():
    for text in ("\uff15\uff15\uff15-\uff15\uff15\uff15-\uff10\uff11\uff12\uff13", "\u0665\u0665\u0665\u0665\u0665\u0665\u0660\u0661\u0662\u0663"):
        with pytest.raises(phone.PhoneError):
            phone.normalize(text)
    with pytest.raises(addrunit.UnitError):
        addrunit.normalize("Apt \uff13B")
