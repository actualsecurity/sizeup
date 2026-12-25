"""All clear on a mayday heard in the words (no button): the "held" list the strip is built from (until All clear,
across a restart), the push, the emergency windows it must not close, and nothing raising it again. Invented data."""
import json
import time

import pytest

from sizeup.cad.alarms import MAX_AGE_S
from sizeup.cad.api import CadApi
from sizeup.cloud.access import Identity
from sizeup.notify import Notifier
from tests.test_alarms import FakeNtfy, _notify_stays_local, ntfy, tx  # noqa: F401  (fixtures)
from tests.test_cad import make_cad, uid
from tests.test_cloud import HubRun, hub_cfg
from tests.test_roles import JORDAN, VAL, people

OP = {"operator": "Casey"}


def mayday(cad, tid="FG1-1", at=None, **kw):
    kw.setdefault("text", "mayday mayday mayday")
    kw.setdefault("rig", "E64")
    kw.setdefault("radio_id", "6401")
    return cad.alarms.on_traffic(tx(tid, at=time.time() - 5 if at is None else at, **kw))


def held(cad):
    return [a["id"] for a in cad.state()["alarms"]["held"]]


def notified(cad, ntfy):
    cad.alarms.notifier = Notifier(ntfy.url, "sizeup-test-alarms-0123", lambda m: None, sleep=lambda s: None)


def titles(cad, ntfy):
    assert cad.alarms.notifier.flush(5)
    return [m["title"] for m in ntfy.got]


# -- the held list -----------------------------------------------------------------------------------------------


def test_an_acknowledged_mayday_is_held_until_all_clear_and_through_a_restart(tmp_path):
    cad = make_cad(tmp_path)
    a = mayday(cad)
    assert held(cad) == []                                         # open: on the banner
    cad.alarm_ack(a["id"], OP)
    assert held(cad) == [a["id"]]
    cad.store.db.execute("UPDATE alarms SET at = at - 86400, end = end - 86400, ack_at = ack_at - 86400, "
                         "created_at = created_at - 86400")        # a day on: still there, nobody cleared it
    again = make_cad(tmp_path)                                     # the hub restarted: the same database
    assert held(again) == [a["id"]]
    again.alarm_clear(a["id"], OP)
    assert held(again) == [] and held(make_cad(tmp_path)) == []


@pytest.mark.parametrize("words", ["mayday mayday", "emergency traffic emergency traffic", "firefighter down",
                                   "PAR is missing one member"])
def test_every_heard_alarm_word_is_a_resolved_kind(tmp_path, words):
    cad = make_cad(tmp_path)
    a = mayday(cad, text=words)
    cad.alarm_ack(a["id"], OP)
    assert held(cad) == [a["id"]]


def test_squawks_notices_and_button_only_alarms_are_not_held(tmp_path):
    cad = make_cad(tmp_path)
    ids = [mayday(cad, "FG1-2", text="", emergency=True)["id"],                      # the button alone
           mayday(cad, "p-1", source="WCPD Ch 1", talkgroup=383, rig="", radio_id="5550001", text="",
                  emergency=True)["id"],                                             # someone else's: a notice
           cad.alarms.on_aircraft({"hex": "a00000", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                   "callsign": "N000ZZ", "at": time.time()})]
    for i in ids:
        cad.alarm_ack(i, OP)
    assert held(cad) == []


def test_a_database_from_before_does_not_fill_the_strip_with_old_maydays(tmp_path):
    cad = make_cad(tmp_path)
    old = mayday(cad, "FG1-1")["id"]
    recent = mayday(cad, "FG1-2")["id"]
    unacked = mayday(cad, "FG1-3")["id"]
    cad.alarm_ack(old, OP)
    cad.alarm_ack(recent, OP)
    db = cad.store.db
    for i in (old, unacked):
        db.execute("UPDATE alarms SET at = at - ?, end = end - ? WHERE id = ?", (MAX_AGE_S + 60, MAX_AGE_S + 60, i))
    db.execute("ALTER TABLE alarms DROP COLUMN held")              # as the release before left it
    new = make_cad(tmp_path)
    assert held(new) == [recent]
    assert [a["id"] for a in new.state()["alarms"]["open"]] == [unacked]        # still on the banner,
    new.alarm_ack(unacked, OP)                                                  # ... and held once seen
    assert held(new) == [unacked, recent]
    assert new.alarms.get(old)["clear_at"] is None
    new.alarm_clear(old, OP)                                                    # (its Radio row still can)
    assert held(make_cad(tmp_path)) == [unacked, recent]           # the upgrade's cut-off is applied once


def test_the_newest_are_kept_when_there_are_more_than_the_list_takes(tmp_path, monkeypatch):
    from sizeup.cad import alarms as m
    monkeypatch.setattr(m, "HELD_MAX", 2)
    cad = make_cad(tmp_path)
    ids = [mayday(cad, f"FG1-{i}", at=time.time() - 60 + i)["id"] for i in range(3)]
    for i in ids:
        cad.alarm_ack(i, OP)
    assert held(cad) == ids[1:]


# -- the server's All clear --------------------------------------------------------------------------------------


def test_all_clear_on_a_heard_mayday_roles_audit_and_the_events_line(tmp_path):
    api = CadApi(make_cad(tmp_path))
    cad = api.cad
    people(cad)
    inc = cad.create({"type": "STRU", "address": "100 Sample St", "operator": "Lt. Ruiz"})
    cad.dispatch(inc["id"], {"unit_ids": [uid(cad, "E64")], "operator": "Lt. Ruiz"})
    a = mayday(cad, at=time.time() + 0.01)
    assert a["incident_id"] == inc["id"]

    def post(email):
        code, raw, _ = api.post(f"/api/cad/alarm/{a['id']}/clear", json.dumps(OP).encode(), Identity(email=email))
        return code, json.loads(raw)
    assert post(VAL)[0] == 403 and cad.alarms.get(a["id"])["clear_at"] is None
    code, out = post(JORDAN)
    assert code == 200 and out["clear_by"].startswith("Jordan") and out["ack_at"]
    assert cad.activity.rows(JORDAN, "action", None, 10)[0]["summary"].startswith("All clear on the emergency alarm")
    lines = [e["text"] for e in cad.full(inc["id"])["events"] if e["kind"] == "alarm"]
    assert "; all clear from Jordan" in lines[-1]


def test_the_link_made_after_the_all_clear_says_so(tmp_path):
    cad = make_cad(tmp_path)
    a = mayday(cad, at=time.time() + 5)                            # (no call for its rig yet)
    assert a["incident_id"] is None
    cad.alarm_clear(a["id"], OP)
    inc = cad.create({"type": "STRU", "address": "100 Sample St", "operator": "Lt. Ruiz"})
    cad.dispatch(inc["id"], {"unit_ids": [uid(cad, "E64")], "operator": "Lt. Ruiz"})
    mayday(cad, at=a["at"], text="mayday mayday mayday, again")     # its transcript revised: linked now
    lines = [e["text"] for e in cad.full(inc["id"])["events"] if e["kind"] == "alarm"]
    assert len(lines) == 2 and "; all clear from Casey" in lines[-1] and "acknowledged" not in lines[-1]


# -- the emergency windows ---------------------------------------------------------------------------------------


def press(cad, tid, at, radio="21514", tg=307, **kw):
    return cad.alarms.on_traffic(tx(tid, source="Fire/EMS 15", talkgroup=tg, radio_id=radio, emergency=True, at=at, **kw))


def open_windows(cad):
    return [w["talkgroup"] for w in cad.alarms.windows.state()]


def test_a_heard_maydays_all_clear_closes_no_emergency_window(tmp_path):
    cad = make_cad(tmp_path)
    sent = []
    cad.alarms.on_clear = sent.append
    press(cad, "307-1", time.time() - 30)                                    # another radio's button
    a = mayday(cad, "307-2", source="Fire/EMS 15", talkgroup=307, radio_id="6401")
    mayday(cad, "307-3", source="Fire/EMS 15", talkgroup=307, radio_id="21514")   # ... and words from that radio
    cad.alarm_clear(a["id"], OP)
    assert open_windows(cad) == [307] and cad.alarms.windows.keeps(383, ["21514"]) == "radio" and sent == []


def test_an_old_button_maydays_all_clear_leaves_a_later_emergencys_window(tmp_path):
    cad = make_cad(tmp_path)
    sent = []
    cad.alarms.on_clear = sent.append
    a = press(cad, "307-1", time.time() - 25 * 60, radio="6401", rig="E64", text="mayday mayday")   # its window ended
    cad.alarm_ack(a["id"], OP)
    press(cad, "307-2", time.time() - 30)                                    # another radio, later, same talkgroup
    cad.alarm_clear(a["id"], OP)
    assert open_windows(cad) == [307] and sent == []


def test_an_old_button_alarms_all_clear_with_no_window_known_is_not_sent_on(tmp_path):
    cad = make_cad(tmp_path)
    a = press(cad, "307-1", time.time() - 25 * 60, radio="6401", rig="E64", text="mayday mayday")
    again = make_cad(tmp_path)                                               # restarted: the hub knows no window
    sent = []
    again.alarms.on_clear = sent.append
    again.alarm_clear(a["id"], OP)
    assert sent == []


def test_a_buttons_own_window_still_closes(tmp_path):
    cad = make_cad(tmp_path)
    sent = []
    cad.alarms.on_clear = sent.append
    a = press(cad, "307-1", time.time() - 30)
    cad.alarm_clear(a["id"], OP)
    assert open_windows(cad) == [] and [x["id"] for x in sent] == [a["id"]]


def test_the_hub_sends_no_all_clear_to_the_station_for_a_heard_mayday(tmp_path):
    hub = HubRun(hub_cfg(tmp_path))
    sent = []
    hub.app._switch = lambda fn, *args: sent.append((fn, *args))
    try:
        cad = hub.app.cad
        press(cad, "307-1", time.time() - 30)
        a = mayday(cad, "307-2", source="Fire/EMS 15", talkgroup=307, radio_id="6401")
        cad.alarm_clear(a["id"], OP)
        time.sleep(0.3)
        assert sent == [] and open_windows(cad) == [307]
    finally:
        hub.close()


# -- not raised again ---------------------------------------------------------------------------------------------


def test_a_revision_after_the_all_clear_raises_nothing_and_a_new_mayday_does(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    notified(cad, ntfy)
    at = time.time() - 30
    a = mayday(cad, at=at)
    cad.alarm_clear(a["id"], OP)
    n = len(titles(cad, ntfy))
    b = mayday(cad, at=at, text="mayday mayday mayday firefighter down")        # the same transmission, better words
    st = cad.state()["alarms"]
    assert b["id"] == a["id"] and b["clear_at"] and st["open"] == [] and st["held"] == []
    assert len(titles(cad, ntfy)) == n
    c = mayday(cad, "FG1-2")                                                    # a new one
    assert c["id"] != a["id"] and [x["id"] for x in cad.state()["alarms"]["open"]] == [c["id"]]
    assert titles(cad, ntfy)[-1].startswith("MAYDAY")


def test_a_cleared_notice_is_not_promoted_and_pushed_later(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    notified(cad, ntfy)
    at = time.time() - 30
    kw = dict(source="WCPD Ch 1", talkgroup=383, radio_id="5550001", emergency=True, text="", rig="")
    n = mayday(cad, "p-1", at=at, **kw)
    cad.alarm_clear(n["id"], OP)
    mayday(cad, "p-1", at=at, **{**kw, "rig": "E64"})                           # found to be our rig's, after
    assert titles(cad, ntfy) == []


def test_a_second_radios_open_emergency_keeps_the_window_until_it_is_cleared_too(tmp_path):
    cad = make_cad(tmp_path)
    sent = []
    cad.alarms.on_clear = sent.append
    now = time.time()
    a = press(cad, "307-1", now - 100, radio="6401", rig="E64")
    b = press(cad, "307-2", now - 15, radio="5801", rig="E58")
    cad.alarm_clear(b["id"], OP)
    assert open_windows(cad) == [307] and cad.alarms.windows.keeps(307, ["6401"]) and sent == []
    assert cad.alarms.windows.state()[0]["alarm_id"] == a["id"]
    cad.alarm_clear(a["id"], OP)
    assert open_windows(cad) == [] and [x["id"] for x in sent] == [a["id"]]
    c = press(cad, "307-3", now - 10, radio="6401", rig="E64")
    d = press(cad, "307-4", now - 5, radio="5801", rig="E58")
    cad.alarm_clear(c["id"], OP)                                   # the window's own first: it moves to the other
    assert open_windows(cad) == [307] and cad.alarms.windows.state()[0]["alarm_id"] == d["id"]


def logged(cad, tid, radio, at, tg=307):
    cad.record_traffic(tx(tid, source="Fire/EMS 15", talkgroup=tg, radio_id=radio, emergency=True, at=at))


def test_after_a_restart_the_window_a_repeat_press_extended_is_still_closed(tmp_path):
    cad = make_cad(tmp_path)
    a = press(cad, "307-1", time.time() - 25 * 60, radio="6401", rig="E64", text="mayday mayday")
    logged(cad, "307-9", "6401", time.time() - 30)                 # its button again: the alarm's end stays
    again = make_cad(tmp_path)
    sent = []
    again.alarms.on_clear = sent.append
    again.alarm_clear(a["id"], OP)
    assert [x["id"] for x in sent] == [a["id"]]


def test_after_a_restart_another_radios_flagged_call_keeps_the_window(tmp_path):
    cad = make_cad(tmp_path)
    a = press(cad, "307-1", time.time() - 60, radio="6401", rig="E64", text="mayday mayday")
    logged(cad, "307-8", "6401", time.time() - 50)
    logged(cad, "307-9", "5801", time.time() - 20)                 # no alarm row of its own (notices off, say)
    again = make_cad(tmp_path)
    sent = []
    again.alarms.on_clear = sent.append
    again.alarm_clear(a["id"], OP)
    assert sent == []


def test_held_until_clear_is_the_one_condition(tmp_path):
    from sizeup.cad.alarms import held_until_clear
    cad = make_cad(tmp_path)
    a = mayday(cad)["id"]
    mayday(cad, "FG1-2", text="", emergency=True, radio_id="6402")

    def ids():
        return [r["id"] for r in cad.store.q(f"SELECT x.id FROM alarms x WHERE {held_until_clear('x')}")]
    assert ids() == [a]                                            # acknowledged or not
    cad.alarm_ack(a, OP)
    assert ids() == [a] == held(cad)
    cad.alarm_clear(a, OP)
    assert ids() == []


def test_the_apps_list_keeps_an_acknowledged_heard_mayday_until_all_clear(tmp_path, monkeypatch, ntfy):
    """Alarms.unresolved (what /api/v1/alarms and the snapshot add): no 12 h or 2 h limit on a held mayday, and the
    newer alarms never push it out. Reading it alerts nobody."""
    cad = make_cad(tmp_path)
    notified(cad, ntfy)
    a = mayday(cad)
    cad.alarm_ack(a["id"], OP)
    ids = lambda: [r["id"] for r in cad.alarms.unresolved()]
    cad.store.db.execute("UPDATE alarms SET at = at - 86400, end = end - 86400, ack_at = ack_at - 86400, "
                         "created_at = created_at - 86400")
    assert ids() == [a["id"]] == held(cad)
    b = mayday(cad, tid="FG1-2", radio_id="6501", rig="E65")          # a newer one, open
    said = titles(cad, ntfy)
    monkeypatch.setattr("sizeup.cad.alarms.UNRESOLVED_MAX", 1)
    assert ids() == [a["id"]]                                        # the held one first
    monkeypatch.undo()
    assert ids() == [a["id"], b["id"]]
    assert titles(cad, ntfy) == said                                 # reading it pushed nothing
    cad.alarm_clear(a["id"], OP)
    assert ids() == [b["id"]]
