"""Unit statuses suggested from the radio (#37, sizeup/cad/statushints.py): the phrases, who said it, what is never
suggested, expiry, accept / dismiss, who may, and what the chronology says."""

import csv
import io
import json

import pytest

from sizeup.cad.api import CadApi
from sizeup.cad.feed import load_cfg
from sizeup.cad.lists import load
from sizeup.cad.statushints import Phrases
from tests.test_radios import Clock, _event_with, cad, tx, uid

P = Phrases(load_cfg(load()).units)


def said(text):
    return [(f.intent, f.units, f.lead) for f in P.find(text)]


@pytest.mark.parametrize("text,intent,units", [
    ("Engine 60 on location, three story commercial, nothing showing, investigating.", "onscene", ["E60"]),
    ("60 Control copies, 2391 responding, 1434.", "enroute", ["2391"]),
    ("E-64 on scene", "onscene", ["E64"]),
    ("Engine 64 is on the scene", "onscene", ["E64"]),
    ("Engine 64 has arrived", "onscene", ["E64"]),
    ("Engine 64 responding with four", "enroute", ["E64"]),
    ("60 Control, Ladder 31 en route", "enroute", ["L31"]),
    ("Ladder 31 enroute", "enroute", ["L31"]),
    ("Engine 64 staged at King and Main", "staging", ["E64"]),
    ("Engine 64 in staging", "staging", ["E64"]),
    ("Engine 64 back in service", "free", ["E64"]),
    ("Engine 64 available", "free", ["E64"]),
    ("Engine 64 returning to quarters", "free", ["E64"]),
    ("Engine 64 clear", "free", ["E64"]),
    ("Engine 64 clearing the scene", "free", ["E64"]),
    ("Engine 64 back in quarters", "quarters", ["E64"]),
    ("Engine 64 out of service", "oos", ["E64"]),
    ("2391 establishing Westchester Avenue command", "command", ["2391"]),
    ("Engine 62 and Engine 64 on location", "onscene", ["E62", "E64"]),
    ("Rye Brook Engine 14 on location", "onscene", ["E14"]),
])
def test_phrases_naming_the_unit(text, intent, units):
    assert said(text)[-1][:2] == (intent, units)


@pytest.mark.parametrize("text,intent,lead", [
    ("Responding.", "enroute", "start"),
    ("Copy, on location", "onscene", "start"),
    ("2391 to 60 Control, responding.", "enroute", "start"),
    ("Engine 64 to 60 Control on location", "onscene", "control"),
    ("We're clear of the scene", "free", "first"),
    ("We're clear", "free", "first"),
    ("I'll be command", "command", "first"),
    ("We are placing ourselves out of service", "oos", "first"),
    ("We're staging on King Street", "staging", "first"),
])
def test_phrases_said_by_the_talker(text, intent, lead):
    assert said(text) == [(intent, [], lead)]


@pytest.mark.parametrize("text", [
    "We're not on location yet", "Engine 64 is not responding", "Engine 64 isn't on scene",
    "Is Engine 64 responding?", "Engine 64, are you on location", "Any units responding", "Confirm you're on location",
    "Advise when on location", "Once on scene advise", "Engine 64 on location in 2 minutes", "On scene in about five",
    "PD is on location", "Hydrant out of service at Main and King", "Patient has arrived at the hospital",
    "Engine 191 on location",                                     # Rye's: mutual aid, not ours
    "Primary search all clear", "Clear.", "Loud and clear", "Clear the building", "Clear to enter",
    "Staging on King Street", "Go to staging", "Report to level one staging", "All units staging on Main",
    "Switch to the command channel", "Who has command?", "Command post at the northeast corner",
    "All responding units be advised", "We're returning to the scene", "We'll be available on the cell",
    "Engine 64 stuck in Route 1 traffic", "Engine sixty-four", "",
])
def test_phrases_that_are_not_a_status(text):
    assert said(text) == []


def test_two_statuses_in_one_breath():
    assert said("23-91 on location, I'll be command") == [("onscene", ["2391"], "unit"), ("command", [], "first")]


# -- the CAD: heard, suggested, shown ---------------------------------------------------------------------------

def setup(tmp_path, units=("E64", "E62")):
    clock = Clock()
    c = cad(tmp_path, clock)
    inc = _event_with(c, list(units), clock)
    clock.t += 30
    return c, clock, inc


def hints(c):
    return c.state()["status_hints"]


def status(c, name):
    return next(u for u in c.store.units() if u["name"] == name)["status"]


def test_named_unit_on_fg1_suggests_on_location_on_its_event(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location, nothing showing"))
    clock.t += 5
    [h] = hints(c)
    assert (h["unit"], h["status"], h["status_name"], h["incident_id"], h["who"]) == ("E64", "OL", "on location", inc["id"], "named")
    assert h["said"] == "Engine 64 on location" and h["text"] == "Engine 64 on location, nothing showing"
    assert h["traffic_id"] == "FG1-1" and h["onto"] is False and h["channel"] == "FG1"
    assert status(c, "E64") == "DP"                      # a suggestion: nothing changed


def test_the_talker_from_its_radio_and_the_caller_from_the_text(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("307-a-call_1-t0", clock.t, "Fire/EMS 15", rig="E62", unit="E62", tg=307, text="Responding."))
    c.record_traffic(tx("FG1-2", clock.t + 1, text="Engine 64 to 60 Control, on location."))   # no ID on FG1: the caller
    by = {h["unit"]: h for h in hints(c)}
    assert (by["E62"]["status"], by["E62"]["who"]) == ("RS", "talker")
    assert (by["E64"]["status"], by["E64"]["who"]) == ("OL", "caller")


def test_the_sentence_naming_a_unit_wins_over_the_talker(tmp_path):
    c, clock, inc = setup(tmp_path, ("E64", "E62", "2391"))
    c.record_traffic(tx("FG1-1", clock.t, rig="2391", text="Engine 62 on location"))
    [h] = hints(c)
    assert (h["unit"], h["who"]) == ("E62", "named")


def test_a_dispatcher_echo_suggests_the_unit_named_once(tmp_path):
    c, clock, inc = setup(tmp_path, ("2391",))
    c.record_traffic(tx("307-b-call_2-t0", clock.t, "Fire/EMS 15", rig="2391", unit="2391", tg=307, text="2391 to 60 Control, responding."))
    c.record_traffic(tx("307-b-call_2-t1", clock.t + 3, "Fire/EMS 15", unit="60 Ctrl OP 7", tg=307,
                        text="60 Control copies, 2391 responding, 1434."))
    [h] = hints(c)
    assert (h["unit"], h["status"], h["traffic_id"]) == ("2391", "RS", "307-b-call_2-t0")


def test_nothing_from_a_dispatcher_alone_or_someone_elses_radio(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("307-c-call_3-t0", clock.t, "Fire/EMS 15", unit="60 Ctrl OP 7", tg=307, text="Responding."))
    c.record_traffic(tx("FG1-3", clock.t + 1, rig="E191", text="On location."))
    assert hints(c) == []


def test_only_our_fire_channels(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("309-d-call_4", clock.t, "Fire/EMS 18", unit="", tg=309, text="Engine 64 on location"))
    c.record_traffic(tx("SOUTH2-1", clock.t + 1, "South 2", text="Engine 64 on location"))
    assert hints(c) == []
    c.record_traffic(tx("333-e-call_5", clock.t + 2, "Airport Incident", unit="", tg=333, text="Engine 64 on location"))
    assert [h["unit"] for h in hints(c)] == ["E64"]


def test_data_file_channels(tmp_path):
    from tests.test_feed import lists_with
    p = lists_with(tmp_path, {})
    d = json.loads(p.read_text())
    d["status_hints"] = {"channels": ["PC repeater"], "talkgroups": [307]}
    p.write_text(json.dumps(d))
    clock = Clock()
    c = cad(tmp_path, clock, lists=str(p))
    _event_with(c, ["E64"], clock)
    clock.t += 30
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    assert hints(c) == []
    c.record_traffic(tx("PCR-1", clock.t + 1, "PC repeater", text="Engine 64 on location"))
    assert [h["traffic_id"] for h in hints(c)] == ["PCR-1"]


def test_no_op_and_backwards_are_not_suggested(tmp_path):
    c, clock, inc = setup(tmp_path)
    e64 = uid(c, "E64")
    c.store.set_unit_status(e64, "OL", "Lt. Ruiz")
    clock.t += 10
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))          # already so
    c.record_traffic(tx("FG1-2", clock.t + 1, text="Engine 64 responding"))       # backwards
    assert hints(c) == []
    c.record_traffic(tx("FG1-3", clock.t + 2, text="Engine 64 now responding to the second address"))   # said so
    assert [(h["unit"], h["status"]) for h in hints(c)] == [("E64", "RS")]
    # available while available (any free status): nothing
    c.store.set_unit_status(uid(c, "E62"), "AV", "Lt. Ruiz")
    clock.t += 10
    c.record_traffic(tx("FG1-4", clock.t, text="Engine 62 back in service"))
    assert all(h["unit"] != "E62" for h in hints(c))


def test_a_status_set_after_the_transmission_was_made_is_not_suggested(tmp_path):
    c, clock, inc = setup(tmp_path)
    heard = clock.t
    clock.t += 20                                  # the transcript comes late; the desk set it meanwhile
    c.store.set_unit_status(uid(c, "E64"), "OL", "Lt. Ruiz")
    c.record_traffic(tx("FG1-1", heard, text="Engine 64 on location"))
    assert hints(c) == []


def test_on_location_needs_a_call(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    clock.t += 30
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    assert hints(c) == []
    c.record_traffic(tx("FG1-2", clock.t + 1, text="Engine 64 out of service"))     # a status off any call: fine
    [h] = hints(c)
    assert (h["unit"], h["status"], h["incident_id"]) == ("E64", "OS", None)


def test_a_unit_not_on_the_call_heard_on_its_channel_goes_on_it_when_accepted(tmp_path):
    c, clock, inc = setup(tmp_path, ("E62",))
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))     # FG1, no ID, one call: linked to it
    [h] = hints(c)
    assert (h["unit"], h["incident_id"], h["incident_number"], h["onto"]) == ("E64", inc["id"], inc["number"], True)
    c.hint(h["id"], "accept", {"operator": "Lt. Ruiz"})
    u = next(u for u in c.store.units() if u["name"] == "E64")
    assert (u["status"], u["incident_id"]) == ("OL", inc["id"])


def test_expiry_and_a_status_changed_by_any_means(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    c.record_traffic(tx("FG1-2", clock.t, text="Engine 62 on location"))
    assert len(hints(c)) == 2
    clock.t += 60
    c.store.set_unit_status(uid(c, "E62"), "RS", "Lt. Ruiz")       # the desk set something else: gone
    assert [h["unit"] for h in hints(c)] == ["E64"]
    clock.t += 300                                                  # five minutes from when it was heard
    assert hints(c) == []
    rows = {r["unit"]: r["outcome"] for r in c.store.q("SELECT unit, outcome FROM status_hints")}
    assert rows == {"E64": "expired", "E62": "stale"}
    # and an old transmission (the startup backfill, a late re-run) never suggests anything
    c.record_traffic(tx("FG1-3", clock.t - 400, text="Engine 64 responding"))
    assert hints(c) == []


def test_accept_sets_the_status_with_where_it_came_from(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location, nothing showing"))
    [h] = hints(c)
    out = c.hint(h["id"], "accept", {"operator": "Lt. Ruiz"})
    assert out["accepted"] and out["status"] == "OL"
    assert status(c, "E64") == "OL"
    ev = c.store.full(inc["id"])["events"][-1]
    assert (ev["kind"], ev["operator"]) == ("status", "Lt. Ruiz")
    assert ev["text"] == "E64 on location. Status from radio (heard 15:07:10 “Engine 64 on location”)"
    a = next(a for a in c.store.full(inc["id"])["assignments"] if a["name"] == "E64")
    assert a["onscene_at"] == clock.t
    assert hints(c) == []
    with pytest.raises(Exception, match="already accepted"):
        c.hint(h["id"], "accept", {})
    r = c.store.one("SELECT outcome, operator, prev_status FROM status_hints WHERE id = ?", (h["id"],))
    assert r == {"outcome": "accepted", "operator": "Lt. Ruiz", "prev_status": "DP"}


def test_command_accepted_takes_command(tmp_path):
    c, clock, inc = setup(tmp_path, ("E64", "2391"))
    c.store.set_unit_status(uid(c, "2391"), "OL", "Lt. Ruiz")
    clock.t += 10
    c.record_traffic(tx("FG1-1", clock.t, rig="2391", text="2391 on location, I'll be Westchester Avenue command"))
    [h] = hints(c)
    assert (h["unit"], h["status"]) == ("2391", "IC")
    c.hint(h["id"], "accept", {"operator": "Lt. Ruiz"})
    assert status(c, "2391") == "IC"
    assert c.store.full(inc["id"])["events"][-1]["text"].startswith("Command: 2391. Status from radio (heard ")


def test_dismiss_is_remembered_for_that_transmission(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    [h] = hints(c)
    assert c.hint(h["id"], "dismiss", {"operator": "Lt. Ruiz"})["dismissed"]
    assert hints(c) == [] and status(c, "E64") == "DP"
    c.comms.retext("FG1-1", "Engine 64 on location.", "done")      # a re-run of the same transmission: not again
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    assert hints(c) == []
    c.record_traffic(tx("FG1-2", clock.t + 5, text="Engine 64 on location"))      # said again: a new suggestion
    assert [h["traffic_id"] for h in hints(c)] == ["FG1-2"]


def test_a_rerun_that_says_something_else_replaces_or_withdraws(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 responding"))
    assert [h["status"] for h in hints(c)] == ["RS"]
    c.comms.retext("FG1-1", "Engine 64 on location", "done")
    assert [h["status"] for h in hints(c)] == ["OL"]
    c.comms.retext("FG1-1", "Engine 64 copy", "done")
    assert hints(c) == []


def test_a_newer_suggestion_for_the_unit_supersedes(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 responding"))
    c.record_traffic(tx("FG1-2", clock.t + 30, text="Engine 64 on location"))
    assert [(h["status"], h["traffic_id"]) for h in hints(c)] == [("OL", "FG1-2")]
    assert c.store.one("SELECT outcome FROM status_hints WHERE traffic_id = 'FG1-1'")["outcome"] == "superseded"


def test_api_permissions_and_activity(tmp_path):
    from sizeup.cloud.access import Identity
    from tests.test_roles import JORDAN, VAL, people
    c, clock, inc = setup(tmp_path)
    api = CadApi(c)
    people(c)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    c.record_traffic(tx("FG1-2", clock.t, text="Engine 62 on location"))
    by = {h["unit"]: h["id"] for h in hints(c)}

    def post(path, email):
        code, raw, _ = api.post(path, b"{}", Identity(email=email))
        return code, json.loads(raw)
    code, out = post(f"/api/cad/hint/{by['E64']}/accept", VAL)              # a viewer sees it, can't take it
    assert code == 403 and status(c, "E64") == "DP"
    assert sorted(h["unit"] for h in json.loads(api.get("/api/cad/state", "")[1])["status_hints"]) == ["E62", "E64"]
    code, out = post(f"/api/cad/hint/{by['E64']}/accept", JORDAN)
    assert code == 200 and status(c, "E64") == "OL"
    assert c.store.full(inc["id"])["events"][-1]["operator"] == "Jordan <jordan@example.org>"
    code, out = post(f"/api/cad/hint/{by['E62']}/dismiss", JORDAN)
    assert code == 200 and status(c, "E62") == "DP"
    acts = [a["summary"] for a in c.activity.rows(JORDAN, "action", None, 10)]
    assert f"Accepted the radio's E64 OL on {inc['number']}" in acts and "Dismissed the radio's E62 OL" in acts
    code, out = post("/api/cad/hint/9999/accept", JORDAN)
    assert code == 400 and out["error"] == "no suggestion 9999"


def test_the_precision_log(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(tx("FG1-1", clock.t, text="Engine 64 on location"))
    c.record_traffic(tx("FG1-2", clock.t, text="Engine 62 on location"))
    by = {h["unit"]: h["id"] for h in hints(c)}
    c.hint(by["E64"], "accept", {"operator": "Lt. Ruiz"})
    c.hint(by["E62"], "dismiss", {"operator": "Lt. Ruiz"})
    rows = list(csv.DictReader(io.StringIO(c.export("status-hints.csv").decode("utf-8-sig"))))
    assert sorted((r["Unit"], r["Suggested"], r["Was"], r["Outcome"], r["Who"]) for r in rows) == [
        ("E62", "OL", "DP", "dismissed", "named"), ("E64", "OL", "DP", "accepted", "named")]
    assert rows[0]["Incident #"] == inc["number"] and rows[0]["Phrase"] == "on location"


@pytest.mark.parametrize("text,units", [
    ("Rescue 40, you can go back in service.", ["R40"]),
    ("Rescue 40 and Engine 60, you can go back in service.", ["R40", "E60"]),
    ("Rescue 40, Engine 60 can go back in service.", ["E60"]),               # said to one about the other
    ("Rescue 40, stand by. Engine 60, you can go back in service.", ["E60"]),
    ("Rescue 40, return to quarters, 1412.", ["R40"]),
    ("Rescue 40, you can go back in service when you're clear.", []),
    ("Rescue 40, can you go back in service?", []),
    ("Rescue 40, don't go back in service.", []),
])
def test_60_control_clearing_units_by_name(text, units):
    """#1385: read only in a dispatcher's words (consider)."""
    assert [u for f in P.cleared(text) for u in f.units] == units


@pytest.mark.parametrize("text", ["Rescue 40 available to respond", "Rescue 40 available if needed",
                                  "Rescue 40 available for the next one", "Rescue 40 returning to 412 Sample Road",
                                  "Rescue 40 returning to the scene"])
def test_available_to_and_returning_to_a_place_free_nobody(text):
    assert [f for f in P.find(text) if f.intent == "free"] == []


@pytest.mark.parametrize("tail", ["returning 10-4", "in service 10-4", "returning, 10-4", "returning per command",
                                  "in service per command", "available on the air", "in service on the air",
                                  "returning on the air", "in service on the radio", "returning on the radio",
                                  "returning on the road", "available in the area", "returning quarters", "returning home",
                                  "returning to the barn", "returning to Port Chester", "returning to Rye Brook",
                                  "returning with all members", "returning with Ladder 31", "returning now, 60 Control",
                                  "in service, on the air", "returning, with all members", "back in service at this time",
                                  "in service and returning to quarters", "returning from the scene"])
def test_ordinary_ways_to_say_free(tail):
    """#1385: what ends such a sentence on the air; also PCFD mode's suggestions."""
    assert any(f.intent == "free" and f.units == ["E60"] for f in P.find(f"Engine 60 {tail}"))


def test_going_in_service_said_by_the_unit_itself():
    assert [(f.intent, f.lead) for f in P.find("We are going in service")] == [("free", "first")]


@pytest.mark.parametrize("tail", ["in service, stretching a line", "in service, water on the fire",
                                  "returning, start another line", "in service, feeding the standpipe",
                                  "returning now with the extinguisher", "returning. Going back to the scene",
                                  "in service on the air, we're on the roof", "returning 10-4, need a tool",
                                  "available, searching the second floor", "in service. Ladder's up. Hose is charged",
                                  "returning with all members to the hydrant", "returning with Ladder 31 and a hose",
                                  "returning to Port Chester Road", "returning on the road side", "returning now for more",
                                  "returning with Ladder 31's saw", "in service, throwing ladders", "in service the second floor"])
def test_a_word_of_work_later_in_the_transmission_frees_nobody(tail):
    assert [f for f in P.find(f"Engine 60 {tail}") if f.intent == "free"] == []


@pytest.mark.parametrize("tail", ["returning, no water used", "returning, water flow alarm", "returning, sprinkler head",
                                  "returning, smoke detector activation, all clear",
                                  "returning, smoke condition was from cooking", "returning, searched and negative",
                                  "returning, pump test complete", "returning from the drill", "in service, clear of the roof",
                                  "available for another call", "in service thank you have a good night",
                                  "returning, food on the stove", "returning, we're not needed", "returning, no extension",
                                  "in service, put us back in quarters", "returning, call if you need us"])
def test_a_final_report_frees(tail):
    """What the call was, said on the way home: a word of work in it is no work."""
    assert any(f.intent == "free" and f.units == ["E60"] for f in P.find(f"Engine 60 {tail}"))


@pytest.mark.parametrize("tail", [
    *(f"{a}, {b}" for a in ("in service", "returning") for b in (
        "investigating", "we're investigating the alarm", "forcing entry", "operating", "going interior",
        "checking for extension", "opening up", "opening up the wall", "standing by", "stand by", "staging", "evacuating",
        "getting gas readings", "mayday", "urgent", "need a sprinkler head", "stay clear of the roof",
        "sprinkler head is flowing", "smoke condition on the second floor", "water flow alarm, stretching a line",
        "no water", "no water used, start another line", "pump test complete, feeding the standpipe", "put the ladder up",
        "bring the saw", "two members on the porch", "searched and negative, going to the attic",
        "clear of the roof, going back up", "no water used yet", "all clear, investigating")),
    "available for another line", "available for another assignment", "returning from the drill for more hose",
    "in service thank you have a good look at the roof"])
def test_at_work_after_all(tail):
    assert [f for f in P.find(f"Engine 60 {tail}") if f.intent == "free"] == []


REPORTS = ["returning, no water used", "returning, water flow alarm", "returning, sprinkler head",
           "returning, smoke detector activation, all clear", "returning, smoke condition was from cooking",
           "returning, searched and negative", "returning, pump test complete", "returning from the drill",
           "in service, clear of the roof", "available for another call", "in service thank you have a good night"]
AT_WORK = ["available, smoke alarms still sounding", "available, searched negative so far",
           "in service, resetting the water flow alarm", "returning, sprinkler head popped",
           "in service, no water needed, we have a gas leak", "returning, searched and negative on one, continuing to two",
           "returning, sprinkler head broken, shutting it down",
           "in service, no lines needed at this time, patient pinned", "returning, pump test complete, continuing to flow",
           "returning, smoke condition from the kitchen", "returning, smoke detector activation on two",
           "in service, silencing the smoke detector", "in service, no extension so far", "in service, fire on the stove",
           "returning, clear of the roof, two still up", "in service, standing by in quarters for a second alarm"]


@pytest.mark.parametrize("tail", AT_WORK)
def test_a_report_with_anything_else_in_it_frees_nobody(tail):
    assert [f for f in P.find(f"Engine 60 {tail}") if f.intent in ("free", "quarters")] == []
    assert P.cleared(f"Engine 60, you can go back in service. {tail}.") == []


def test_a_report_frees_with_the_usual_words_around_it():
    for tail in REPORTS:
        for text in (f"Engine 60 {tail}.", f"Engine 60 to 60 Control, {tail}.", f"Copy, Engine 60 {tail}, thank you.",
                     f"Engine 60 {tail} at this time, 60 Control.", f"Engine 60 is {tail}. 60 out."):
            assert any(f.intent == "free" and f.units in (["E60"], []) for f in P.find(text)), text     # ([]: the caller's)


def test_one_unknown_word_in_a_report_frees_nobody():
    """Any word, anywhere after the unit: what isn't known isn't a finished report. (Fixed seed.)"""
    import random
    r = random.Random(1385)
    words = """still pinned trapped leak burning flowing broken resetting silencing continuing patient kitchen upstairs two
        three gas shutting removing cutting inside waiting assisting working zebra carry hot popped sounding so far not yet
        almost partial heavy the a on at with our their under behind""".split()
    for _ in range(3000):
        tail = r.choice(REPORTS)
        said = tail.replace(",", " ,").split()
        first = 2 if said[:2] == ["in", "service"] else 1
        known = tail in ("returning from the drill", "in service thank you have a good night")
        at = r.randint(first, len(said)) if not known else r.randint(first, len(said) - 1)
        word = r.choice(words)
        if not known and "," in said:
            at = r.randint(said.index(",") + 1, len(said))
        text = "Engine 60 " + " ".join([*said[:at], word, *said[at:]]).replace(" ,", ",")
        if word in ("the", "a") and any(x in text for x in ("the the", "a a ")):
            continue
        assert [f for f in P.find(text) if f.intent == "free"] == [], text


@pytest.mark.parametrize("text", ["Mayday, Rescue 40 is back in quarters.", "Rescue 40 in quarters. Mayday, mayday.",
                                  "Urgent, Rescue 40 in quarters.", "Mayday. Rescue 40 out of service."])
def test_a_mayday_moves_nobody_off_a_call(text):
    assert [f.intent for f in P.find(text) if f.intent not in ("enroute", "onscene", "staging", "command")] == []


def test_a_mayday_anywhere_frees_nobody():
    for text in ("Mayday, mayday. Engine 60 in service.", "Urgent. Rescue 40 returning.", "Mayday. Engine 60 clear, available."):
        assert [f for f in P.find(text) if f.intent == "free"] == []
    assert P.cleared("Rescue 40, you can go back in service. Engine 60, mayday.") == []


def test_the_work_is_another_units():
    assert [f.units for f in P.find("Rescue 40 returning. Engine 60, stretch another line.") if f.intent == "free"] == [["R40"]]
    assert [f.units for f in P.cleared("Rescue 40, you can go back in service. Engine 60, stretch a line.")] == [["R40"]]
    assert P.cleared("Rescue 40, you can go back in service. Leave the hose line.") == []


@pytest.mark.parametrize("loop", ["60 ", "1412 ", "Engine 60 returning ", "in service and ", "10-4 ", "with Ladder 31 and ",
                                  "returning. ", "Engine 60, ", "on the air "])
def test_a_transcript_that_loops_is_read_in_bounded_time(loop):
    import time
    t = time.process_time()
    P.find("Engine 60 returning " + loop * 200 + "x")
    P.cleared("Engine 60 " + loop * 200 + "x")
    assert time.process_time() - t < 1.5


# -- a unit's number in words (#1654) -----------------------------------------------------------------------------


@pytest.mark.parametrize("text,intent,units", [
    ("Tower ladder two on location", "onscene", ["TL2"]),
    ("Two three nine four is responding", "enroute", ["2394"]),
    ("Twenty-three ninety-four responding", "enroute", ["2394"]),
    ("Two, three, nine, two responding", "enroute", ["2392"]),
    ("Engine fourteen on scene", "onscene", ["E14"]),
    ("Engine sixty-four back in service", "free", ["E64"]),
    ("Engine six, three en route", "enroute", ["E63"]),
    ("Rescue forty returning", "free", ["R40"]),
    ("sixty control, Engine six one on location", "onscene", ["E61"]),
    ("Sixty, twenty-three ninety-one responding", "enroute", ["2391"]),
    ("Engine sixty-two and Engine sixty-four on location", "onscene", ["E62", "E64"]),
])
def test_phrases_with_the_number_in_words(text, intent, units):
    assert said(text) == [(intent, units, "unit")]
    f = P.find(text)[0]
    assert f.said in text and f.phrase in text.lower() and text[f.at:].lower().startswith(f.phrase)


@pytest.mark.parametrize("text,number", [
    ("Six four on location", "64"), ("Sixty-four on scene", "64"), ("ten four, six four on location", "64"),
    ("Two three nine zero on location", "2390"),
])
def test_a_bare_number_in_words_is_the_talkers_own_or_nothing(text, number):
    f = P.find(text)[-1]
    assert (f.lead, f.number, f.units) == ("number", number, [])


@pytest.mark.parametrize("text", [
    "two responding", "Sixty on location", "two oh five South Street", "sixty four King Street",
    "at sixteen twelve", "at twenty three ninety one", "box two three nine one", "route six four",
    "Engine two, two people", "Engine six, two patients", "six four people", "twelve minutes",
    "Tower ladder two hundred feet", "Engine sixty 4", "Engine six more", "a lot of two", "ten four", "ten fourteen",
    "Engine one ninety one", "Engine sixty four hundred",
])
def test_number_words_that_are_no_unit(text):
    assert P.in_digits(text)[0] == text and P.named(text) == []


def test_a_count_after_a_comma_is_not_part_of_the_number():
    assert [c for _, _, c in P.named("Ladder thirty, one more, Engine sixty-four, two patients")] == ["L30", "E64"]


def test_number_words_keep_their_places_in_the_text():
    text = "Ladder thirty, one patient. Engine six four, Ladder thirty-one on location."
    assert [(text[a:b], c) for a, b, c in P.named(text)] == [
        ("Ladder thirty", "L30"), ("Engine six four", "E64"), ("Ladder thirty-one", "L31")]
    f = P.find(text)[-1]
    assert (f.units, f.addressee, f.said) == (["L31"], ["E64"], "Ladder thirty-one on location.")


def test_releases_and_repairs_read_numbers_in_words():
    assert [f.units for f in P.cleared("Rescue forty. You can go back in service.")] == [["R40"]]
    assert [f.said for f in P.cleared("Engine six four, you can go back in service.")] == [
        "Engine six four, you can go back in service"]
    fixed, fixes = P.repair("Engine six one on vacation.")
    assert fixed == "Engine six one on location." and fixes[0]["at"] == P.find(fixed)[0].at
