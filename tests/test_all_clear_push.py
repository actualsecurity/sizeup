"""The All clear's push (sizeup/cad/alarms.py _push_all_clear): once, and never read as "all of it is over" while
another alarm is open. Invented data; a local stand-in ntfy."""
import time

import pytest

from tests.test_alarms import _notify_stays_local, ntfy, tx  # noqa: F401  (fixtures)
from tests.test_all_clear_heard import OP, mayday, notified, titles
from tests.test_cad import make_cad


def button(cad, tid, rig, radio, at=None):
    return mayday(cad, tid, text="", emergency=True, rig=rig, radio_id=radio, at=at)["id"]


def body(cad, ntfy):
    titles(cad, ntfy)
    return ntfy.got[-1]["message"]


def test_an_all_clear_is_pushed_once(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    notified(cad, ntfy)
    a = mayday(cad)
    cad.alarm_clear(a["id"], OP)                                   # cleared without an Acknowledge first
    with pytest.raises(Exception, match="already cleared"):
        cad.alarm_clear(a["id"], OP)
    got = titles(cad, ntfy)
    assert len(got) == 2 and got[1].startswith("All clear: MAYDAY") and "STILL OPEN" not in ntfy.got[1]["message"]
    assert "all clear from Casey" in ntfy.got[1]["message"] and ntfy.got[1]["topic"] == "sizeup-test-alarms-0123"
    assert ntfy.got[1]["priority"] == 4


def test_an_open_button_emergency_is_counted(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    a = mayday(cad)["id"]
    b = button(cad, "FG1-2", "L31", "3101")
    cad.alarm_ack(b, OP)                                           # seen is not resolved
    notified(cad, ntfy)
    cad.alarm_clear(a, OP)
    assert "STILL OPEN: 1 other alarm" in body(cad, ntfy) and "another from" not in ntfy.got[-1]["message"]


@pytest.mark.parametrize("cleared", ["voice", "button"])
def test_the_same_units_other_alarm_is_said_by_name(tmp_path, ntfy, cleared):
    cad = make_cad(tmp_path)
    b = button(cad, "FG1-2", "E64", "6401", at=time.time() - 200)
    a = mayday(cad)["id"]
    assert a != b
    notified(cad, ntfy)
    cad.alarm_clear(a if cleared == "voice" else b, OP)
    said = "emergency button" if cleared == "voice" else "mayday"
    assert f"STILL OPEN: 1 other alarm (another from E64: {said} at " in body(cad, ntfy)


def test_old_never_cleared_ones_and_drills_beside_a_real_one_do_not_count(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    a = mayday(cad)["id"]
    old = button(cad, "FG1-2", "L31", "3101")
    cad.store.db.execute("UPDATE alarms SET at = at - ? WHERE id = ?", (13 * 3600, old))
    drill = button(cad, "FG1-3", "E58", "5801")
    cad.store.db.execute("UPDATE alarms SET drill = 1 WHERE id = ?", (drill,))
    real = mayday(cad, "FG1-4", rig="E60", radio_id="6001")["id"]
    notified(cad, ntfy)
    cad.alarm_clear(a, OP)
    assert "STILL OPEN: 1 other alarm" in body(cad, ntfy)
    cad.alarm_clear(drill, OP)                                     # a drill's says what is open, real or not
    assert "STILL OPEN: 1 other alarm" in body(cad, ntfy) and titles(cad, ntfy)[-1].startswith("DRILL: All clear")
    cad.alarm_clear(real, OP)
    assert "STILL OPEN" not in body(cad, ntfy)


def test_a_notice_an_aircraft_and_the_backlog_from_before_are_not_pushed(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    notified(cad, ntfy)
    n = mayday(cad, "p-1", source="WCPD Ch 1", talkgroup=383, rig="", radio_id="5550001", text="", emergency=True)
    air = cad.alarms.on_aircraft({"hex": "a00000", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                  "callsign": "N000ZZ", "at": time.time()}, push=False)
    cad.alarm_clear(n["id"], OP)
    cad.alarm_clear(air, OP)
    assert titles(cad, ntfy) == []
    old = mayday(cad, "FG1-3")["id"]
    cad.store.db.execute("UPDATE alarms SET held = 0 WHERE id = ?", (old,))
    sent = len(titles(cad, ntfy))
    cad.alarm_clear(old, OP)
    assert len(titles(cad, ntfy)) == sent
