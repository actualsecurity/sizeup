"""A rig off a call: At quarters when it never went, Available until it is back when it did (#1655)."""
import pytest

from sizeup.cad import eta, mapview, offcall, rigs
from sizeup.cad.service import Cad, Settings
from tests.test_auto_release import own_call, wait
from tests.test_dispatch_modes import AutoRig
from tests.test_full_department import R
from tests.test_group_release import line, rig  # noqa: F401 (the fixture)
from tests.test_incident_sources import T0
from tests.test_opchannel import ROWS
from tests.test_talking import asks, talk
from tests.test_radios import Clock, _event_with, cad, uid

HOUR = 3600.0


def close(c, iid):
    return c.close(iid, {"disposition": c.lists.disposition_codes[0], "operator": "JD"})


def status(c, name):
    return next(u["status"] for u in c.store.units() if u["name"] == name)


def set_status(c, name, st):
    c.unit_status(uid(c, name), {"status": st, "operator": "JD"})


def last(c, name):
    return c.store.q("SELECT old_status, new_status, incident_id, operator FROM unit_history WHERE unit_id = ? "
                     "ORDER BY id DESC LIMIT 1", (uid(c, name),))[0]


# -- the decisions ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("went, q, before, out, got", [
    (False, "AQ", "", False, ("AQ", False)),      # never went
    (True, "AQ", "", False, ("AV", False)),       # went: on its way back
    (False, "AQ", "AV", False, ("AV", True)),     # a person had it out driving
    (False, "AQ", "", True, ("AV", False)),       # still on the way back from an earlier call
    (False, "", "", False, ("AV", False)),        # no in-quarters status: nothing changes
])
def test_left_to(went, q, before, out, got):
    assert offcall.left_to(went, "AV", q, before, out) == got


@pytest.mark.parametrize("age, back, arrived, hand, later, got", [
    (HOUR, HOUR, False, False, False, True),
    (HOUR - 1, HOUR, False, False, False, False),
    (HOUR * 9, 0.0, False, False, False, False),  # off
    (HOUR * 9, HOUR, False, True, True, False),   # a person's stays
    (10.0, 0.0, True, False, False, True),        # its device at the firehouse
    (10.0, HOUR, True, True, False, True),        # ... released by a person, then home
    (10.0, HOUR, True, True, True, False),        # ... said Available after that
])
def test_due(age, back, arrived, hand, later, got):
    assert offcall.due(1000.0, 1000.0 + age, back, arrived, hand, later) is got


@pytest.mark.hand_dispatch_gate
def test_its_radio_says_in_quarters_off_every_call(rig):
    rig.cad.store.set_unit_status(uid(rig.cad, "E60"), "AV", "JD", by="person")
    rig.at(100)
    line(rig, 1, 90, "Engine 60 in quarters", rig_="E60")
    assert rig.status("E60") == "AQ"


# -- on the CAD ------------------------------------------------------------------------------------------------

def test_never_went_is_at_quarters_and_went_is_available_for_an_hour(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E60", "E61"], clock)
    set_status(c, "E60", "RS")
    clock.t += 300
    close(c, a["id"])
    assert status(c, "E60") == "AV" and status(c, "E61") == "AQ"
    clock.t += HOUR - 1
    assert c.to_quarters() == []
    clock.t += 1
    lines = len(c.full(a["id"])["events"])
    assert c.to_quarters() == ["E60"]
    assert status(c, "E60") == "AQ" and len(c.full(a["id"])["events"]) == lines
    assert last(c, "E60") == {"old_status": "AV", "new_status": "AQ", "incident_id": None, "operator": offcall.OP}
    assert c.to_quarters() == []


def test_available_set_by_a_person_stays(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    set_status(c, "E60", "AV")                       # out driving
    a = _event_with(c, ["E60", "E61"], clock)
    set_status(c, "E61", "RS")
    set_status(c, "E61", "AV")                       # said back in service after the call
    close(c, a["id"])
    assert status(c, "E60") == "AV"
    clock.t += 5 * HOUR
    assert c.to_quarters() == []
    assert status(c, "E60") == "AV" and status(c, "E61") == "AV"


def test_an_app_answer_alone_is_never_went(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E60"], clock)
    e60 = uid(c, "E60")
    aid = c.store.one("SELECT id FROM assignments WHERE unit_id = ?", (e60,))["id"]
    with c.store.tx() as db:                         # one only the app has put on (chiefcars.py)
        db.execute("INSERT INTO app_units (assignment_id, person, seq, added_at) VALUES (?, 'p', 1, ?)", (aid, clock.t))
    c.store.set_unit_status(e60, "RS", "JD \u00b7 app answer", by="app")
    assert status(c, "E60") == "RS" and c.store.app_put_since(e60, 0)
    close(c, a["id"])
    assert status(c, "E60") == "AQ"


def test_a_new_call_stops_the_timer_and_a_restart_loses_nothing(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E60", "E61"], clock)
    set_status(c, "E60", "RS")
    set_status(c, "E61", "RS")
    close(c, a["id"])
    clock.t += 600
    b = _event_with(c, ["E60"], clock)
    c.shutdown()
    clock.t += 2 * HOUR
    c = Cad(Settings(db=str(tmp_path / "cad.sqlite")), log=lambda m: None, clock=clock)
    assert c.to_quarters() == ["E61"]
    assert status(c, "E60") == "DP"
    close(c, b["id"])                                # never went to the second, and long back from the first
    assert status(c, "E60") == "AQ"


def test_never_went_to_a_second_call_while_still_on_the_way_back(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E60"], clock)
    set_status(c, "E60", "RS")
    close(c, a["id"])
    clock.t += 300
    b = _event_with(c, ["E60"], clock)
    clock.t += 60
    close(c, b["id"])
    assert status(c, "E60") == "AV"
    clock.t += HOUR
    assert c.to_quarters() == ["E60"]


def test_chiefs_cars_and_other_departments_are_left_alone(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["2391", "E14"], clock)
    close(c, a["id"])
    assert status(c, "2391") == "AV" and status(c, "E14") == "AV"
    clock.t += 5 * HOUR
    assert c.to_quarters() == []


def test_the_minutes_are_one_setting_and_zero_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(rigs, "RETURN_MAX_S", rigs.RETURN_MAX_S)
    clock = Clock()
    c = cad(tmp_path, clock)
    c.settings.post("dispatch", {"action": "set", "key": "back_min", "value": 30, "operator": "JD"})
    assert rigs.RETURN_MAX_S == 1800.0
    a = _event_with(c, ["E60"], clock)
    set_status(c, "E60", "RS")
    close(c, a["id"])
    clock.t += 1800
    assert c.to_quarters() == ["E60"]
    c.settings.post("dispatch", {"action": "set", "key": "back_min", "value": 0, "operator": "JD"})
    assert rigs.RETURN_MAX_S == HOUR                 # on the way back still lasts an hour
    b = _event_with(c, ["E61"], clock)
    set_status(c, "E61", "RS")
    close(c, b["id"])
    clock.t += 9 * HOUR
    assert c.to_quarters() == []


def test_released_before_the_update(tmp_path):
    """Rows from before unit_hand: automation's and a close's Available goes At quarters, a person's own stays."""
    clock = Clock()
    c = cad(tmp_path, clock)
    set_status(c, "E62", "AV")
    a = _event_with(c, ["E60", "E61"], clock)
    set_status(c, "E60", "RS")
    set_status(c, "E61", "RS")
    clock.t += 10
    set_status(c, "E61", "AV")
    clock.t += 10
    close(c, a["id"])
    clock.t += 2 * HOUR
    with c.store.tx() as db:                         # as the old code left it
        db.execute("DELETE FROM unit_hand")
        db.execute("UPDATE meta SET value = ? WHERE key = ?", (str(clock.t), offcall.SINCE_KEY))
    assert c.to_quarters() == ["E60"]


def test_a_release_while_the_sweep_is_looking_is_seen_next_time(tmp_path, monkeypatch):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E61"], clock)
    set_status(c, "E61", "RS")
    real = c.store.look

    def look(sql, args=()):
        got = real(sql, args)
        if "AS set_at" in sql:                       # the sweep has read: now the release commits
            monkeypatch.setattr(c.store, "look", real)
            close(c, a["id"])
        return got

    monkeypatch.setattr(c.store, "look", look)
    assert c.to_quarters() == [] and status(c, "E61") == "AV"
    clock.t += HOUR
    assert c.to_quarters() == ["E61"]


def test_an_older_rows_answer_is_asked_once(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    set_status(c, "E62", "AV")
    clock.t += 10
    with c.store.tx() as db:
        db.execute("DELETE FROM unit_hand")
        db.execute("UPDATE meta SET value = ? WHERE key = ?", (str(clock.t), offcall.SINCE_KEY))
    asked = []

    def rows(sql, args=()):
        asked.append(sql)
        return c.store.q(sql, args)

    h = c.store.one("SELECT * FROM unit_history ORDER BY id DESC LIMIT 1")
    known: dict = {}
    assert offcall.is_hand(rows, h, (), known) and offcall.is_hand(rows, h, (), known)
    assert sum("FROM events" in s for s in asked) == 1


@pytest.mark.parametrize("going", ["RS", "OL"])
def test_moved_from_a_call_it_went_to_and_the_second_closes(tmp_path, going):
    clock = Clock()
    c = cad(tmp_path, clock)
    _event_with(c, ["E60"], clock)
    set_status(c, "E60", going)
    clock.t += 300
    b = c.create({"type": "STRU", "address": "1 Main St"})
    c.dispatch(b["id"], {"unit_ids": [uid(c, "E60")], "operator": "JD"})     # no responding time there
    clock.t += 300
    close(c, b["id"])
    assert status(c, "E60") == "AV"
    clock.t += HOUR - 1
    assert c.to_quarters() == []
    clock.t += 1
    assert c.to_quarters() == ["E60"]


def released(rig) -> None:
    """E60 freed by automation, off every call, at T0 + 100."""
    rig.at(100)
    rig.cad.store.set_unit_status(uid(rig.cad, "E60"), "RS", "Radio \u00b7 auto", by="radio")
    rig.cad.store.set_unit_status(uid(rig.cad, "E60"), "AV", "Radio \u00b7 auto", by="radio")


@pytest.mark.hand_dispatch_gate
@pytest.mark.parametrize("words", ["Engine 60 responding", "Engine 60 on location"])
def test_heard_out_since_the_release_starts_the_hour_again(rig, words):
    released(rig)
    rig.at(3400)
    line(rig, 1, 3400, words, rig_="E60")
    assert rig.status("E60") == "AV"                 # only suggested, or not even that
    rig.at(3800)
    assert rig.cad.to_quarters() == []
    rig.at(3400 + HOUR)
    assert rig.cad.to_quarters() == ["E60"]


@pytest.mark.hand_dispatch_gate
def test_a_dismissed_suggestion_does_not_count(rig):
    released(rig)
    rig.at(3400)
    line(rig, 1, 3400, "Engine 60 responding", rig_="E60")
    [h] = rig.cad.status_hints()
    rig.cad.hints.dismiss(h["id"], "JD")
    rig.at(100 + HOUR)
    assert rig.cad.to_quarters() == ["E60"]


def test_heard_responding_before_it_is_on_the_call(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E61"], clock)
    clock.t += 60
    with c.store.tx() as db:                         # "Engine 60 responding", still only a suggestion
        db.execute("INSERT INTO status_hints (traffic_id, unit, unit_id, status, intent, who, heard_at, created_at, "
                   "expires_at) VALUES ('t', 'E60', ?, 'RS', 'enroute', 'talker', ?, ?, ?)",
                   (uid(c, "E60"), clock.t, clock.t, clock.t + 300))
    clock.t += 30
    c.store.assign(a["id"], [uid(c, "E60")], "JD")
    close(c, a["id"])
    assert status(c, "E60") == "AV" and status(c, "E61") == "AQ"


def test_arrived_at_the_firehouse(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    a = _event_with(c, ["E60"], clock)
    set_status(c, "E60", "RS")
    close(c, a["id"])
    clock.t += 60
    assert c.store.to_quarters({uid(c, "E60"): clock.t - 60}) == ["E60"]


def test_a_rig_that_never_went_is_not_shared_as_on_its_way_back(tmp_path):
    from tests.test_rig_location import make
    clock = Clock()
    c = make(tmp_path, clock)[0]
    a = _event_with(c, ["E60"], clock)
    clock.t += 900                                   # on it long, never responding
    close(c, a["id"])
    assert c.rigs.sharing("E60").reason == "in_quarters"


# -- the county's time for the call itself ----------------------------------------------------------------------


@pytest.mark.hand_dispatch_gate
@pytest.mark.parametrize("listed, also, word, got", [
    ((), "", "on_location", "AV"),                # one rig of ours, start to end: it went
    ((), "", "responding", "AV"),
    ((), "", "dispatched", "AQ"),                 # no en route or on scene time at all
    (("M7",), "", "on_location", "AQ"),           # beside another department's
    ((), "E62", "on_location", "AQ"),             # another of ours was on it earlier
    (("E62",), "", "on_location", "AQ"),          # ... or the county lists one nobody put on
    ((), "2391", "on_location", "AQ"),            # beside a chief's car: the time may be the chief's
])
def test_the_calls_own_time_is_the_one_rigs(tmp_path, listed, also, word, got):
    r = AutoRig(tmp_path)
    if "E62" in listed:
        r.mode("pcfd")
    r.created(units=listed)
    iid = r.incidents()[0]["id"]
    if r.inc()["status"] == "queued":
        r.cad.accept(iid, {"operator": "Lt. Test"})
    if also:
        r.put_on(iid, also)
        r.at(30)
        set_status(r.cad, also, "AV")
    r.at(60)
    r.put_on(iid, "E60")
    r.at(300)
    r.change(times={"dispatched": T0, word: T0 + 200})
    close(r.cad, iid)
    assert status(r.cad, "E60") == got


def test_a_status_heard_on_no_call_is_shown_nowhere_and_kept_a_day(rig):
    kept = lambda: [r["traffic_id"] for r in rig.cad.store.q("SELECT traffic_id FROM status_hints ORDER BY heard_at")]
    for i in rig.cad.store.q("SELECT id FROM incidents WHERE status != 'closed'"):
        close(rig.cad, i["id"])
    line(rig, 1, 2 * HOUR, "Engine 60 on location", rig_="E60")
    assert len(kept()) == 1 and rig.cad.status_hints() == [] and b"E60" not in rig.cad.hints.csv()
    line(rig, 2, 27 * HOUR, "Engine 60 on location", rig_="E60")
    assert len(kept()) == 1


# -- with the rig's talk taken as Responding (talking.py) ------------------------------------------------------


@pytest.mark.hand_dispatch_gate
@pytest.mark.parametrize("at, mark", [(100, True), (700, False)])      # shown unconfirmed; asked, one tap
def test_a_rig_back_in_quarters_leaves_nothing_open_and_its_late_talk_puts_nothing_back(tmp_path, at, mark):
    r = R(tmp_path)
    r.cad.source_rows = lambda: ROWS
    r.at(0)
    iid = own_call(r, ("E61", "E62"))
    talk(r, at, who="E61")
    assert asks(r, iid) == ([] if mark else ["E61"])
    r.at(900)
    close(r.cad, iid)
    free = "AV" if mark else "AQ"                                        # its talk counted: it went
    assert r.status("E61") == free and r.status("E62") == "AQ"
    r.at(900 + HOUR)
    r.cad.to_quarters()
    talk(r, at + 40, n=3, who="E61")                                     # said before the release, text only now
    talk(r, at + 60, n=5, who="E62")
    wait(r, 900 + HOUR + 200)
    inc = r.cad.full(iid)
    assert r.status("E61") == "AQ" and r.status("E62") == "AQ"
    assert inc["auto"]["responding_asks"] == []
    assert not [a for a in inc["assignments"] if not a["cleared_at"] or a.get("unconfirmed")]


# -- by the drive home, when nothing says where it is (#1703) ---------------------------------------------------

NEAR = (41.0100, -73.6700)          # about a kilometre from Headquarters
FAR = (41.6000, -73.6700)           # a longer drive than the hour
MARGIN = offcall.MARGIN_MIN * 60.0


def went_and_cleared(c, clock, at=NEAR):
    """E60, housed at Headquarters, went to a call at `at` (None: no point on the map) and was released. -> the drive."""
    c.unit_station(uid(c, "E60"), {"station": "PCFD Headquarters"})
    a = _event_with(c, ["E60"], clock)
    with c.store.tx() as db:
        db.execute("UPDATE incidents SET lat = ?, lon = ? WHERE id = ?", (*(at or (None, None)), a["id"]))
    set_status(c, "E60", "RS")
    clock.t += 300
    close(c, a["id"])
    assert status(c, "E60") == "AV"
    home = next(f["ll"] for f in c.firehouses if f["name"] == "PCFD Headquarters")
    return eta.drive_s([at[1], at[0]], home, c.eta) if at else 0.0


def put(c, clock, lat, lon):
    c.positions = lambda: {"E60": {"lat": lat, "lon": lon, "at": clock.t}}


def test_at_quarters_after_the_drive_home_and_its_margin(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    drive = went_and_cleared(c, clock)
    clock.t += drive + MARGIN - 2
    assert c.to_quarters() == []
    clock.t += 3
    assert c.to_quarters() == ["E60"] and status(c, "E60") == "AQ"


@pytest.mark.parametrize("at", [FAR, None])
def test_the_hour_is_the_most_and_is_for_a_call_with_no_point(tmp_path, at):
    clock = Clock()
    c = cad(tmp_path, clock)
    went_and_cleared(c, clock, at)
    clock.t += HOUR - 1
    assert c.to_quarters() == []
    clock.t += 1
    assert c.to_quarters() == ["E60"]


def test_zero_turns_the_estimate_off_too(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    went_and_cleared(c, clock)
    c.store.back_s = lambda: 0.0
    clock.t += 9 * HOUR
    assert c.to_quarters() == []


def test_heard_out_since_the_release_gets_the_hour(tmp_path, monkeypatch):
    clock = Clock()
    c = cad(tmp_path, clock)
    went_and_cleared(c, clock)
    heard_at = clock.t
    monkeypatch.setattr(offcall, "heard", lambda rows, uid, since: heard_at)
    clock.t += HOUR - 1
    assert c.to_quarters() == []
    clock.t += 1
    assert c.to_quarters() == ["E60"]


def test_a_fresh_position_away_from_home_stops_every_timer(tmp_path):
    clock = Clock()
    c = cad(tmp_path, clock)
    went_and_cleared(c, clock)
    for _ in range(3):
        clock.t += HOUR
        put(c, clock, *NEAR)
        assert c.to_quarters() == []
    clock.t += mapview.POSITION_MAX_AGE_S + 1                       # the phone went quiet: from the release again
    c.positions = lambda: {"E60": {"lat": NEAR[0], "lon": NEAR[1], "at": clock.t - mapview.POSITION_MAX_AGE_S - 1}}
    assert c.to_quarters() == ["E60"]
