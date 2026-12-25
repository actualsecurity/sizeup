"""Which emergency buttons are pushed (sizeup/cad/alarms.py push_decision; the owner, 2026-12-25: "only push pcfd
emergency button pushes to the phones or rigs related to our calls"). Invented data; a local stand-in ntfy."""
import time

import pytest

from sizeup.cad import alarms as m
from tests.test_alarms import _notify_stays_local, ntfy, tx  # noqa: F401  (fixtures)
from tests.test_all_clear_heard import OP, notified, titles
from tests.test_cad import make_cad, uid

THEIRS = "E14"                      # Rye Brook's engine: on the boards, not the department's
FIRE = {"source": "Fire/EMS 15", "talkgroup": 307}


def button(cad, tid="t-1", rig="", radio_id="5550001", text="", at=None, **kw):
    kw.setdefault("source", "FG1")
    return cad.alarms.on_traffic(tx(tid, text, rig=rig, radio_id=radio_id, emergency=True, at=at, **kw))


def setup(tmp_path, ntfy):
    cad = make_cad(tmp_path)
    notified(cad, ntfy)
    return cad


def call(cad, *units, typ="STRU"):
    inc = cad.create({"type": typ, "address": "100 S Ridge St", "operator": "Lt. Ruiz"})
    if units:
        cad.dispatch(inc["id"], {"unit_ids": [uid(cad, u) for u in units], "operator": "Lt. Ruiz"})
    return inc["id"]


def pushed(cad, ntfy):
    return [t for t in titles(cad, ntfy) if t.startswith("EMERGENCY BUTTON")]


def shown(cad, aid):
    a = next(x for x in cad.state()["alarms"]["open"] if x["id"] == aid)
    return a["pushed"], a.get("push_why", "")


# -- the rule ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("channel", [{}, FIRE])
def test_another_departments_button_is_on_the_console_and_not_pushed(tmp_path, ntfy, channel):
    cad = setup(tmp_path, ntfy)
    call(cad, "E64")                                                # our call, which they aren't on
    a = button(cad, rig=THEIRS, **channel)
    assert a["level"] == "alarm" and shown(cad, a["id"]) == (0, m.PUSH_WHY[m.NOPUSH_NOT_OURS])
    assert pushed(cad, ntfy) == []
    assert cad.alarms.push_decision(a["id"])[:2] == (False, m.NOPUSH_NOT_OURS)


@pytest.mark.parametrize("rig", ["E64", "2398", "ROAD239", f"{THEIRS}, L31"])
def test_our_units_button_is_pushed(tmp_path, ntfy, rig):
    cad = setup(tmp_path, ntfy)
    a = button(cad, rig=rig, **FIRE)
    assert len(pushed(cad, ntfy)) == 1 and shown(cad, a["id"]) == (1, "")


@pytest.mark.parametrize("unit", [THEIRS, "2421"])
def test_another_departments_unit_on_our_open_call_is_pushed(tmp_path, ntfy, unit):
    cad = setup(tmp_path, ntfy)
    iid = call(cad, "E64", unit)
    a = button(cad, rig=unit, **FIRE)
    assert len(pushed(cad, ntfy)) == 1 and a["incident_id"] == iid


def test_an_unidentified_radio_on_our_fireground_is_pushed(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    button(cad, "t-1", radio_id="0A0A")
    button(cad, "t-2", radio_id="")
    assert len(pushed(cad, ntfy)) == 2


def test_an_unidentified_radio_on_a_shared_channel_needs_a_call(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, "t-1", **FIRE)
    assert pushed(cad, ntfy) == [] and shown(cad, a["id"]) == (0, m.PUSH_WHY[m.NOPUSH_NO_CALL])
    call(cad, "E64")
    button(cad, "t-2", radio_id="5550002", **FIRE)
    cad.alarms.recheck()                                            # ... and the first, now a call is on
    assert len(pushed(cad, ntfy)) == 2


def test_a_shared_channel_no_open_call_uses_is_not_pushed(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    cad.settings_post("alarms", {"action": "set", "key": "channels", "value": ["FG1", "tg:307", "tg:555", "tg:556"],
                                 "operator": "Casey"})
    iid = call(cad, "E64")
    cad.opchan.assign(iid, 556, "manual", time.time() - 60)         # the call is known to work elsewhere
    a = button(cad, "t-1", source="Ops 5", talkgroup=555)
    assert pushed(cad, ntfy) == []
    cad.opchan.assign(iid, 555, "manual", time.time() - 60)         # a late move: now it is that channel's
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1 and cad.alarms.get(a["id"])["push_note"] == m.PUSH_CALL_ON_CHANNEL


def test_channel_use_unknown_any_open_emergency_call_counts(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    cad.settings_post("alarms", {"action": "set", "key": "channels", "value": ["tg:555"], "operator": "Casey"})
    call(cad, "E64")
    button(cad, "t-1", source="Ops 5", talkgroup=555)
    assert len(pushed(cad, ntfy)) == 1


def test_a_notice_is_pushed_only_once_it_is_ours(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    call(cad, "E64")                                                # an open call isn't using their talkgroup
    a = button(cad, "p-1", source="WCPD Ch 1", talkgroup=383)
    cad.alarms.recheck()
    assert a["level"] == "notice" and pushed(cad, ntfy) == []
    cad.save_radio({"system": "p25", "radio_id": "5550001", "unit": "L31", "operator": "Casey"})
    cad.alarms.recheck()
    a = cad.alarms.get(a["id"])
    assert (a["level"], a["rig"], a["pushed"]) == ("alarm", "L31", 1)
    assert len(pushed(cad, ntfy)) == 1 and "L31" in pushed(cad, ntfy)[0]


# -- late ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("restart", [False, True])
def test_a_radio_identified_late_is_pushed_once(tmp_path, ntfy, restart):
    cad = setup(tmp_path, ntfy)
    a = button(cad, **FIRE)
    assert pushed(cad, ntfy) == []
    cad.save_radio({"system": "p25", "radio_id": "5550001", "unit": "E64", "operator": "Casey"})
    if restart:
        cad = setup(tmp_path, ntfy)                                 # the hub restarted: the same database
    cad.alarms.recheck()
    cad.alarms.recheck()
    setup(tmp_path, ntfy).alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1 and "E64" in pushed(cad, ntfy)[0]
    assert "after: our unit" in ntfy.got[-1]["message"] and cad.alarms.get(a["id"])["pushed"] == 1


@pytest.mark.parametrize("restart", [False, True])
def test_a_unit_assigned_late_is_pushed_once(tmp_path, ntfy, restart):
    cad = setup(tmp_path, ntfy)
    a = button(cad, rig=THEIRS, **FIRE)
    iid = call(cad, "E64")
    cad.alarms.recheck()
    assert pushed(cad, ntfy) == []
    cad.dispatch(iid, {"unit_ids": [uid(cad, THEIRS)], "operator": "Lt. Ruiz"})
    if restart:
        cad = setup(tmp_path, ntfy)
    cad.alarms.recheck()
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1 and cad.alarms.get(a["id"])["incident_id"] == iid


def test_a_repeat_press_that_names_the_rig_pushes(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, "t-1", **FIRE)
    b = button(cad, "t-2", rig="E64", **FIRE)
    assert b["id"] == a["id"] and b["rig"] == "E64" and len(pushed(cad, ntfy)) == 1


def test_mayday_heard_in_its_words_pushes_it(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, rig=THEIRS)
    assert pushed(cad, ntfy) == []
    button(cad, rig=THEIRS, text="mayday mayday mayday")
    button(cad, rig=THEIRS, text="mayday mayday mayday, roof")
    got = titles(cad, ntfy)
    assert len(got) == 1 and "MAYDAY" in got[0] and cad.alarms.get(a["id"])["pushed"] == 1


def test_mayday_words_after_the_all_clear_of_an_unpushed_button_are_still_pushed(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, rig=THEIRS)
    cad.alarm_clear(a["id"], OP)
    button(cad, rig=THEIRS, text="mayday mayday mayday")
    got = titles(cad, ntfy)
    assert len(got) == 1 and got[0].startswith("Already cleared: ") and "all clear from Casey" in ntfy.got[-1]["message"]


def test_two_radios_at_once(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    ours = button(cad, "t-1", rig="E64", radio_id="6401", **FIRE)
    theirs = button(cad, "t-2", rig=THEIRS, radio_id="1401", **FIRE)
    assert ours["id"] != theirs["id"] and len(pushed(cad, ntfy)) == 1 and "E64" in pushed(cad, ntfy)[0]
    one = button(cad, "t-3", rig=THEIRS, radio_id="1402, 5550009", **FIRE)    # one of the two unnamed, no call
    assert cad.alarms.push_decision(one).reason == m.NOPUSH_NO_CALL


def test_past_the_age_limit_nothing_is_pushed_late(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, **FIRE)
    cad.save_radio({"system": "p25", "radio_id": "5550001", "unit": "E64", "operator": "Casey"})
    old = m.MAX_AGE_S * m.LATE_FILL_SLACK + 60
    cad.store.db.execute("UPDATE alarms SET at = at - ?, end = end - ? WHERE id = ?", (old, old, a["id"]))
    cad.alarms.recheck()
    assert pushed(cad, ntfy) == []


def test_the_limit_for_a_first_alert_is_one_public_rule(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = cad.alarms.get(button(cad, **FIRE)["id"])
    end = float(a["end"] or a["at"])
    assert m.first_alert_until({**a, "repeat_at": None}) == pytest.approx(end + 33 * 60)
    assert m.first_alert_until({**a, "repeat_at": end + 100}) == pytest.approx(end + 100 + 33 * 60)
    for dt, n in ((5, 0), (-5, 1)):                                  # just past it, just inside it: the sender agrees
        cad.store.db.execute("UPDATE alarms SET repeat_at = ?, rig = 'E64' WHERE id = ?",
                             (cad.alarms.clock() - 33 * 60 - dt, a["id"]))
        cad.alarms.recheck()
        assert len(pushed(cad, ntfy)) == n


def test_an_all_cleared_button_is_never_pushed_late(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, **FIRE)
    cad.alarm_clear(a["id"], OP)
    cad.save_radio({"system": "p25", "radio_id": "5550001", "unit": "E64", "operator": "Casey"})
    cad.alarms.recheck()
    assert titles(cad, ntfy) == []


# -- Acknowledged, All clear, STILL OPEN ---------------------------------------------------------------------------


def test_acknowledged_and_all_clear_only_for_what_was_pushed(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    theirs = button(cad, "t-1", rig=THEIRS)
    cad.alarm_ack(theirs["id"], OP)
    cad.alarm_clear(theirs["id"], OP)
    assert titles(cad, ntfy) == []
    ours = button(cad, "t-2", rig="E64", radio_id="6401")
    other = button(cad, "t-3", rig=THEIRS, radio_id="1401")
    cad.alarm_ack(ours["id"], OP)
    cad.alarm_clear(ours["id"], OP)
    got = titles(cad, ntfy)
    assert len(got) == 3 and got[1].startswith("Acknowledged") and got[2].startswith("All clear")
    assert "STILL OPEN" not in ntfy.got[-1]["message"] and other["id"]


def test_still_open_counts_pushed_ones_and_heard_maydays(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, "t-1", rig="E64", radio_id="6401")
    button(cad, "t-2", rig=THEIRS, radio_id="1401")                 # not pushed: not counted
    heard = button(cad, "t-3", rig=THEIRS, radio_id="1402", text="mayday mayday")
    cad.store.db.execute("UPDATE alarms SET pushed = 0 WHERE id = ?", (heard["id"],))     # even if its push failed
    cad.alarm_clear(a["id"], OP)
    titles(cad, ntfy)
    assert "STILL OPEN: 1 other alarm" in ntfy.got[-1]["message"]


def test_a_row_from_before_behaves_as_it_did(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, rig=THEIRS)
    cad.store.db.execute("UPDATE alarms SET pushed = NULL, push_note = '' WHERE id = ?", (a["id"],))
    cad.alarms.recheck()
    assert titles(cad, ntfy) == []                                  # never pushed late
    cad.alarm_ack(a["id"], OP)
    cad.alarm_clear(a["id"], OP)
    assert [t.split(":")[0] for t in titles(cad, ntfy)] == ["Acknowledged", "All clear"]


# -- unchanged, and in doubt ---------------------------------------------------------------------------------------


def test_heard_drill_and_aircraft_are_pushed_as_before(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, "t-1", rig=THEIRS, text="mayday mayday")
    cad.settings_post("alarms", {"action": "set", "key": "drill", "value": True, "operator": "Casey"})
    b = button(cad, "t-2", rig=THEIRS, radio_id="1402")
    air = cad.alarms.on_aircraft({"hex": "a00000", "code": "7700", "meaning": "squawk 7700 (emergency)",
                                  "callsign": "N000ZZ", "at": time.time()})
    assert [cad.alarms.push_decision(i).reason for i in (a["id"], b["id"], air)] == [m.PUSH_HEARD, m.PUSH_DRILL,
                                                                                    m.PUSH_AIRCRAFT]
    assert len(titles(cad, ntfy)) == 3


@pytest.mark.parametrize("broken", ["radios", "calls", "units"])
def test_when_it_cannot_be_told_it_is_pushed(tmp_path, ntfy, monkeypatch, broken):
    cad = setup(tmp_path, ntfy)

    def boom(*a, **kw):
        raise RuntimeError("invented")
    if broken == "radios":
        monkeypatch.setattr(cad.radios, "resolve", boom)
    elif broken == "calls":
        monkeypatch.setattr(cad.alarms, "_on_call", boom)
    else:
        monkeypatch.setattr(cad.radios, "pcfd", [])
    a = button(cad, rig=THEIRS, **FIRE)
    assert len(pushed(cad, ntfy)) == 1 and a["push_note"] == m.PUSH_UNSURE
    assert button(cad, "p-1", radio_id="5550002", source="WCPD Ch 1", talkgroup=383)["level"] == "notice"
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1                              # a notice stays one


def test_a_push_that_could_not_be_queued_is_tried_again(tmp_path, ntfy, monkeypatch):
    cad = setup(tmp_path, ntfy)
    real = cad.alarms.notifier.send
    monkeypatch.setattr(cad.alarms.notifier, "send", lambda *a, **kw: False)
    a = button(cad, rig="E64")
    assert a["pushed"] == 0 and "push_why" not in a
    monkeypatch.setattr(cad.alarms.notifier, "send", real)
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1


# -- for a second sender (the app's pushes) ------------------------------------------------------------------------


def test_the_decision_is_a_pure_read_and_on_push_says_the_late_yes_once(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    heard = []
    cad.alarms.on_push = lambda a, d: heard.append((a["id"], d.reason))
    a = button(cad, **FIRE)
    rev, row = cad.store.rev, cad.store.one("SELECT * FROM alarms")
    for _ in range(3):
        assert cad.alarms.push_decision(a) == cad.alarms.push_decision(a["id"]) == (False, m.NOPUSH_NO_CALL, None)
    assert (cad.store.rev, cad.store.one("SELECT * FROM alarms")) == (rev, row) and heard == []
    cad.alarms.recheck()
    assert cad.store.rev == rev                                     # nothing new: nothing written
    cad.save_radio({"system": "p25", "radio_id": "5550001", "unit": "E64", "operator": "Casey"})
    assert cad.alarms.push_decision(a).reason == m.PUSH_OUR_UNIT and heard == []
    cad.alarms.recheck()
    cad.alarms.recheck()
    assert heard == [(a["id"], m.PUSH_OUR_UNIT)]


def test_the_watch_thread_rechecks_on_the_cad_of_record_only(tmp_path, monkeypatch):
    cad = make_cad(tmp_path)
    ran = []
    monkeypatch.setattr(m, "RECHECK_S", 0.01)
    monkeypatch.setattr(cad.alarms, "recheck", lambda: ran.append(1))
    for active, expected in ((lambda: False, False), (lambda: True, True)):
        stop = __import__("threading").Event()
        t = __import__("threading").Thread(target=cad.alarms.watch, args=(stop, active))
        t.start()
        time.sleep(0.2)
        stop.set()
        t.join(5)
        assert bool(ran) is expected


# -- found in review ----------------------------------------------------------------------------------------------


def test_a_county_fire_talkgroup_counts_while_a_calls_channel_is_unknown_police_never(tmp_path, ntfy, monkeypatch):
    cad = setup(tmp_path, ntfy)
    monkeypatch.setattr(cad.opchan, "names", lambda: {555: "Fire/EMS 31"})
    call(cad, "E64")
    button(cad, "t-1", source="Fire/EMS 31", talkgroup=555)
    button(cad, "t-2", radio_id="5550002", source="WCPD Ch 1", talkgroup=383)
    button(cad, "t-3", radio_id="5550003", source="South 2")
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 2 and not any("WCPD" in t for t in pushed(cad, ntfy))


def test_a_call_entered_long_after_the_button_still_counts(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, at=time.time() - 8 * 60, **FIRE)
    call(cad, "E64")
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1 and cad.alarms.get(a["id"])["pushed"] == 1


def test_a_repeat_press_keeps_an_unpushed_one_young(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = button(cad, "t-1", **FIRE)
    old = m.MAX_AGE_S * m.LATE_FILL_SLACK + 60
    cad.store.db.execute("UPDATE alarms SET at = at - ?, end = end - ? WHERE id = ?", (old, old, a["id"]))
    b = button(cad, "t-2", **FIRE)
    assert b["id"] == a["id"] and pushed(cad, ntfy) == []
    call(cad, "E64")
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1


def test_a_radio_named_with_no_unit_may_be_ours(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    cad.save_radio({"system": "p25", "radio_id": "5550001", "label": "FF Tester", "operator": "Casey"})
    a = button(cad, **FIRE)
    assert len(pushed(cad, ntfy)) == 1 and a["push_note"] == m.PUSH_NAMED


@pytest.mark.parametrize("asked", ["242_FAST", "DPT242"])
def test_a_department_asked_for_as_a_whole_is_on_the_call(tmp_path, ntfy, asked):
    cad = setup(tmp_path, ntfy)
    iid = call(cad, "E64")
    button(cad, "t-1", rig="2421")
    assert pushed(cad, ntfy) == []
    cad.store.assign(iid, [uid(cad, asked)], "Lt. Ruiz", attach=True)
    cad.alarms.recheck()
    button(cad, "t-2", rig="E13", radio_id="1302")                  # another department, not asked for
    assert len(pushed(cad, ntfy)) == 1 and "2421" in pushed(cad, ntfy)[0]


# -- a heard mayday on a shared channel (the owner: "for now it should not") ---------------------------------------


def mayday_tx(cad, tid="m-1", text="mayday mayday mayday", rig=THEIRS, radio_id="1401", **kw):
    kw.setdefault("source", "Fire/EMS 15")
    kw.setdefault("talkgroup", 307)
    return cad.alarms.on_traffic(tx(tid, text, rig=rig, radio_id=radio_id, **kw))


def maydays(cad, ntfy):
    return [t for t in titles(cad, ntfy) if "MAYDAY" in t and not t.startswith(("Acknowledged", "All clear"))]


@pytest.mark.parametrize("who", [{}, {"rig": "", "radio_id": "5550001"}])
def test_another_departments_shared_mayday_with_no_call_is_on_the_console_only(tmp_path, ntfy, who):
    cad = setup(tmp_path, ntfy)
    a = mayday_tx(cad, **who)
    assert a["level"] == "alarm" and shown(cad, a["id"]) == (0, m.PUSH_WHY[m.NOPUSH_MAYDAY])
    cad.alarm_ack(a["id"], OP)
    assert [x["id"] for x in cad.state()["alarms"]["held"]] == [a["id"]]        # the screens: as ever
    cad.alarm_clear(a["id"], OP)
    assert titles(cad, ntfy) == []


@pytest.mark.parametrize("channel", [{"source": "FG1", "talkgroup": None}, {"source": "PC repeater", "talkgroup": None},
                                     {"source": "", "talkgroup": None}])
def test_a_mayday_on_our_own_or_an_unclassed_channel_is_always_pushed(tmp_path, ntfy, channel):
    cad = setup(tmp_path, ntfy)
    cad.settings_post("alarms", {"action": "set", "key": "channels", "value": ["FG1", "PC repeater", "tg:307"],
                                 "operator": "Casey"})
    a = dict(mayday_tx(cad, source="FG1", talkgroup=None), source="")
    cad.store.db.execute("UPDATE alarms SET channel = ? WHERE id = ?", (channel["source"], a["id"]))
    assert cad.alarms.push_decision(a["id"]).reason == m.PUSH_HEARD
    assert len(maydays(cad, ntfy)) == 1


@pytest.mark.parametrize("kw, why", [
    ({"rig": "E64"}, m.PUSH_OUR_UNIT),
    ({"text": "mayday mayday, Engine 64 is trapped"}, m.PUSH_NAMES_US),
    ({"text": "mayday mayday, Port Chester, we have a man down"}, m.PUSH_NAMES_US),
    ({"text": "mayday mayday, all Rye Brook units"}, m.PUSH_NAMES_US),
    ({"text": "mayday mayday, PCFD"}, m.PUSH_NAMES_US),
])
def test_a_shared_mayday_that_is_ours_or_names_us_is_pushed(tmp_path, ntfy, kw, why):
    cad = setup(tmp_path, ntfy)
    a = mayday_tx(cad, **kw)
    assert len(maydays(cad, ntfy)) == 1 and cad.alarms.get(a["id"])["push_note"] == why


def test_a_shared_mayday_from_a_unit_on_our_call_is_pushed(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    iid = call(cad, "E64", THEIRS)
    a = mayday_tx(cad)
    assert len(maydays(cad, ntfy)) == 1 and a["push_note"] == m.PUSH_ON_OUR_CALL and a["incident_id"] == iid


def test_an_open_emergency_call_of_ours_pushes_a_shared_mayday_unless_it_works_elsewhere(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    cad.settings_post("alarms", {"action": "set", "key": "channels", "value": ["tg:307", "tg:555"], "operator": "Casey"})
    iid = call(cad, "E64")
    cad.opchan.assign(iid, 556, "manual", time.time() - 60)
    a = mayday_tx(cad, "m-1", source="Ops 5", talkgroup=555)
    assert maydays(cad, ntfy) == [] and a["pushed"] == 0
    assert mayday_tx(cad, "m-2", radio_id="1402")["push_note"] == m.PUSH_OPEN_EMERGENCY      # dispatch: every call
    cad.opchan.assign(iid, 555, "manual", time.time() - 60)
    cad.alarms.recheck()
    assert len(maydays(cad, ntfy)) == 2


@pytest.mark.parametrize("restart", [False, True])
def test_our_mayday_seconds_before_our_call_exists_is_pushed_when_it_does(tmp_path, ntfy, restart):
    cad = setup(tmp_path, ntfy)
    a = mayday_tx(cad, rig="", radio_id="5550001", at=time.time() - 40)
    assert maydays(cad, ntfy) == []
    if restart:
        cad = setup(tmp_path, ntfy)
    call(cad)                                                      # the page lands after the mayday, no unit yet
    cad.alarms.recheck()
    cad.alarms.recheck()
    assert len(maydays(cad, ntfy)) == 1 and cad.alarms.get(a["id"])["pushed"] == 1
    assert "s after: we have an open emergency call" in ntfy.got[-1]["message"]


@pytest.mark.parametrize("late", ["unit", "radio", "words"])
def test_a_shared_mayday_that_turns_out_ours_later_is_pushed_once(tmp_path, ntfy, late):
    cad = setup(tmp_path, ntfy)
    unit = THEIRS if late == "unit" else ""
    mayday_tx(cad, rig=unit, radio_id="5550001")
    assert maydays(cad, ntfy) == []
    if late == "unit":
        inc = cad.create({"type": "NOTIF", "address": "100 S Ridge St", "operator": "Lt. Ruiz"})     # not an emergency
        cad.store.assign(inc["id"], [uid(cad, THEIRS)], "Lt. Ruiz", attach=True)
    elif late == "radio":
        cad.save_radio({"system": "p25", "radio_id": "5550001", "unit": "E64", "operator": "Casey"})
    else:
        mayday_tx(cad, rig="", radio_id="5550001", text="mayday mayday, this is Port Chester Engine 64")
    cad.alarms.recheck()
    cad.alarms.recheck()
    assert len(maydays(cad, ntfy)) == 1


def test_an_all_clear_before_our_page_lands_does_not_lose_the_mayday(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    a = mayday_tx(cad)
    cad.alarm_clear(a["id"], OP)
    call(cad, "E64")
    cad.alarms.recheck()
    cad.alarms.recheck()
    got = maydays(cad, ntfy)                                          # told, as resolved: never a live MAYDAY
    assert len(got) == 1 and got[0].startswith("Already cleared: ") and ntfy.got[-1]["priority"] == 4
    assert "all clear from Casey" in ntfy.got[-1]["message"]


def test_a_live_mayday_is_never_worded_as_cleared(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    mayday_tx(cad)
    call(cad, "E64")
    cad.alarms.recheck()
    got = maydays(cad, ntfy)
    assert len(got) == 1 and "cleared" not in got[0].lower() and ntfy.got[-1]["priority"] == 5


def test_the_switch_off_pushes_every_heard_mayday_as_before(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    cad.settings_post("alarms", {"action": "set", "key": "shared_mayday_ours_only", "value": False, "operator": "Casey"})
    a = mayday_tx(cad)
    assert len(maydays(cad, ntfy)) == 1 and a["push_note"] == m.PUSH_HEARD
    with pytest.raises(Exception, match="true or false"):
        cad.settings_post("alarms", {"action": "set", "key": "shared_mayday_ours_only", "value": "no",
                                     "operator": "Casey"})


@pytest.mark.parametrize("broken", ["radios", "calls", "matcher"])
def test_a_shared_mayday_that_cannot_be_judged_is_pushed(tmp_path, ntfy, monkeypatch, broken):
    cad = setup(tmp_path, ntfy)

    def boom(*a, **kw):
        raise RuntimeError("invented")
    target = {"radios": (cad.radios, "resolve"), "calls": (cad.alarms, "_open_calls"),
              "matcher": (cad.feed, "_refresh")}[broken]
    monkeypatch.setattr(*target, boom)
    mayday_tx(cad)
    assert len(maydays(cad, ntfy)) == 1


def test_button_and_words_push_if_either_rule_says_so(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    cad.settings_post("alarms", {"action": "set", "key": "channels", "value": ["tg:307", "tg:555"], "operator": "Casey"})
    a = mayday_tx(cad, "m-1", rig="", radio_id="5550001", emergency=True)
    assert maydays(cad, ntfy) == [] and a["pushed"] == 0
    iid = cad.create({"type": "NOTIF", "address": "100 S Ridge St", "operator": "Lt. Ruiz"})["id"]
    cad.opchan.assign(iid, 555, "manual", time.time() - 60)        # not an emergency: the button's rule alone
    b = mayday_tx(cad, "m-2", rig="", radio_id="5550002", emergency=True, source="Ops 5", talkgroup=555)
    assert b["push_note"] == m.PUSH_CALL_ON_CHANNEL and len(titles(cad, ntfy)) == 1


@pytest.mark.parametrize("words", [
    "mayday mayday this is PC", "mayday, member down at P.C.", "mayday mayday Engine sixty four",
    "mayday mayday Engine six four", "mayday mayday Rescue forty", "mayday Tower Ladder two",
    "mayday chief twenty three ninety one",
])
def test_the_ways_we_are_named_on_the_air(tmp_path, ntfy, words):
    cad = setup(tmp_path, ntfy)
    assert mayday_tx(cad, text=words)["push_note"] == m.PUSH_NAMES_US and len(maydays(cad, ntfy)) == 1


@pytest.mark.parametrize("words", ["mayday mayday PC PD on scene", "mayday mayday Engine sixty seven of Purchase",
                                   "mayday mayday one two three"])
def test_words_that_do_not_name_us(tmp_path, ntfy, words):
    cad = setup(tmp_path, ntfy)
    mayday_tx(cad, text=words)
    assert maydays(cad, ntfy) == []


@pytest.mark.parametrize("button_only", [False, True])
def test_an_alias_of_ours_with_no_unit(tmp_path, ntfy, button_only):
    cad = setup(tmp_path, ntfy)
    mayday_tx(cad, rig="", radio_id="5550001", unit="PC-FD 12", emergency=button_only,
              text="" if button_only else "mayday mayday I'm trapped")
    assert len(titles(cad, ntfy)) == 1


def test_another_models_transcript_naming_us_pushes_it_late(tmp_path, ntfy):
    cad = setup(tmp_path, ntfy)
    t = tx("m-9", "mayday mayday", source="Fire/EMS 15", talkgroup=307, rig=THEIRS, radio_id="1401")
    cad.record_traffic(t)
    cad.alarms.on_traffic(t)
    assert maydays(cad, ntfy) == []
    cad.store.db.execute("UPDATE radio_traffic SET alt_text = 'mayday Engine 64' WHERE id = 'm-9'")
    cad.alarms.recheck()
    assert len(maydays(cad, ntfy)) == 1


def test_a_crash_while_building_the_push_is_tried_again(tmp_path, ntfy, monkeypatch):
    cad = setup(tmp_path, ntfy)

    def boom(*a, **kw):
        raise RuntimeError("invented")
    real = cad.alarms._push
    monkeypatch.setattr(cad.alarms, "_push", boom)
    a = button(cad, rig="E64")
    assert a["pushed"] == 0
    monkeypatch.setattr(cad.alarms, "_push", real)
    cad.alarms.recheck()
    assert len(pushed(cad, ntfy)) == 1
