"""Whose phone is the rig, and responding from it (#1482, the `rig_signs` feature): all of the pick, the phone leaving
the firehouse and the rig's radio. Invented people and places."""
import contextlib
import json
import threading

import pytest

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.switches import Switches
from sizeup.cad import rigs as rig
from sizeup.cad.talking import Riding
from tests.test_api_v1_rigs import fits
from tests.test_chief_cars import a_call
from tests.test_rig_follow import CY, DEE, FAR_AWAY, PD, All, empty, place, tied
from tests.test_rig_location import person, status_of, uid


def signs(hub):
    hub.f.signs = True                       # `rig_signs`
    return hub


@pytest.fixture
def hub(tmp_path):
    return signs(tied(tmp_path))


def county(hub, inc, *units):
    """A tracked call with these on it, put there as the county's."""
    with hub.cad.store.tx() as db:
        db.execute("INSERT OR REPLACE INTO auto_incidents (incident_id, tracked_at) VALUES (?, ?)",
                   (inc["id"], hub.clock.t))
    hub.cad.store.assign(inc["id"], [uid(hub.cad, u) for u in units], "County · auto", by="county")


def pick(hub, inc, unit, who, phone):
    """"To the station" with this rig."""
    return hub.answer(inc, "station", unit, who, phone, turn=False)


def answered(hub):
    """The call, Dee's "to the station" with her own rig, the rig put on it."""
    inc = empty(hub)
    pick(hub, inc, "E60", hub.dee, PD)
    hub.clock.t += 13
    county(hub, inc, "E60")
    return inc


def key_up(hub, unit="E60", after=15, **row):
    """A transmission on a fireground channel, the words wrong."""
    hub.clock.t += after
    row = {"id": f"k{hub.clock.t}-{unit}", "start": hub.clock.t, "end": hub.clock.t + 2, "rig": unit, "text": "mumble",
           "channel": sorted(hub.cad.s.tactical)[0], "updated_at": hub.clock.t, **row}
    with hub.cad.store.tx() as db:
        db.execute(f"INSERT INTO radio_traffic ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                   list(row.values()))


def at(hub, north):
    try:
        got = place(hub, north)
    except Exception as e:  # noqa: BLE001 - "not at the station" is an answer here
        got = {"refused": type(e).__name__}
    hub.turn()
    return got


def home(hub, fixes=2):
    for _ in range(fixes):
        at(hub, 20)


def leave(hub):
    at(hub, 400)
    went = hub.clock.t
    at(hub, 700)
    return went


def assignment(hub):
    return hub.cad.store.one("SELECT * FROM assignments WHERE unit_id = ? ORDER BY id DESC LIMIT 1", (uid(hub.cad, "E60"),))


def responding(hub, unit="E60"):
    return status_of(hub.cad, unit) == "RS"


def asked(hub):
    hub.clock.t += 30                        # the radio log has had its time (ASK_WAIT_S)
    return hub.cad.rigs.choice.tied_asks("E60")


def steps(hub):
    return hub.cad.store.q("SELECT * FROM auto_steps WHERE source = 'rig' AND kind = 'status' AND undone_at IS NULL")


def test_the_call_replayed_in_the_house_one_fix_a_key_up_and_leaving(hub):
    answered(hub)
    home(hub, 1)                             # one fix only, already in the house
    key_up(hub, call_id="c1", turn=0)
    went = leave(hub)
    assert responding(hub) and not asked(hub) and assignment(hub)["enroute_at"] == went and len(steps(hub)) == 1
    assert "E60" in hub.cad.positions()


def test_the_phones_own_report_of_the_firehouse_stands_for_the_fix(hub, monkeypatch):
    house = next(f for f in hub.cad.firehouses if f["name"] == "PCFD Headquarters")
    monkeypatch.setattr(hub.r, "house_of", lambda person: house["id"], raising=False)
    answered(hub)
    key_up(hub)
    went = leave(hub)
    assert responding(hub) and assignment(hub)["enroute_at"] == went


def test_keyed_up_in_quarters_without_leaving(hub):
    answered(hub)
    home(hub)
    key_up(hub)
    at(hub, 30)
    assert not responding(hub) and not steps(hub) and not asked(hub)


@pytest.mark.parametrize("other", [None, {"unit": "E59"}, {"dispatcher": 1}, {"tones": "1000"}])
def test_leaving_with_no_key_up_of_that_rig_asks(hub, other):
    answered(hub)
    home(hub)
    if other:
        key_up(hub, **other)
    leave(hub)
    assert not responding(hub) and asked(hub)


@pytest.mark.parametrize("first", ["", "E59", "E60"])
def test_a_later_part_of_a_call_is_doubtful_and_asks(hub, first):
    """The log can put a rig's ID on the operator's voice: only a call the rig opened is clean."""
    answered(hub)
    home(hub)
    key_up(hub, first, call_id="c1", turn=0, dispatcher=int(not first))
    if first == "E60":                       # (its own opening part would be clean)
        with hub.cad.store.tx() as db:
            db.execute("UPDATE radio_traffic SET rig = 'E59'")
    key_up(hub, call_id="c1", turn=1)
    leave(hub)
    assert not responding(hub) and asked(hub)


def test_a_call_the_rig_opened_is_clean_however_soon_after_60_control(hub):
    answered(hub)
    home(hub)
    key_up(hub, "", dispatcher=1, call_id="c1", turn=0)
    key_up(hub, after=3, call_id="c2", turn=0)
    leave(hub)
    assert responding(hub) and not asked(hub)


def test_leaving_long_into_the_call(hub):
    answered(hub)
    home(hub)
    key_up(hub)
    for _ in range(100):
        at(hub, 20)
    leave(hub)
    assert not responding(hub)


def test_in_pcfd_dispatching_the_phone_is_the_rig_and_the_status_waits_for_the_dispatcher(hub, monkeypatch):
    answered(hub)
    monkeypatch.setattr(hub.cad.auto, "mode", lambda: "pcfd")
    home(hub)
    key_up(hub)
    leave(hub)
    assert not responding(hub) and not steps(hub) and "E60" in hub.cad.positions()


def test_two_rigs_leaving_one_house_each_by_its_own_radio(hub):
    hub.yes(hub.cy, "phone-cy")
    inc = answered(hub)
    county(hub, inc, "E59")
    pick(hub, inc, "E59", hub.cy, "phone-cy")
    home(hub)
    key_up(hub, "E59")
    leave(hub)
    assert not responding(hub)


def test_two_people_leaving_together_do_not_replace_the_radio(hub):
    hub.yes(hub.cy, "phone-cy")
    inc = answered(hub)
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20, 400, 700):
        at(hub, north)
        hub.near_call(hub.cy, "phone-cy", north)
        hub.turn()
    assert not responding(hub) and "E60" not in hub.cad.positions()


def test_a_transmission_minutes_later_is_not_about_the_moment(hub):
    answered(hub)
    home(hub)
    leave(hub)
    key_up(hub, after=240)
    at(hub, 900)
    assert not responding(hub) and "E60" not in hub.cad.positions()


def test_a_tap_alone_gives_neither_and_a_yes_waits_for_the_rig_to_be_responding(hub):
    answered(hub)
    home(hub)
    leave(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    at(hub, 900)
    assert not responding(hub) and "E60" not in hub.cad.positions()
    hub.clock.t += 400                       # long after the departure: by a dispatcher
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    at(hub, 1200)
    at(hub, 1300)                            # (two places away, as always)
    assert "E60" in hub.cad.positions() and not steps(hub)


def test_never_seen_at_home_but_moving_away_after_the_key_up_is_asked_and_a_yes_sets_nothing(hub):
    answered(hub)
    key_up(hub)
    at(hub, 400)
    at(hub, 700)
    assert not responding(hub) and asked(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    at(hub, 900)
    assert not responding(hub) and "E60" not in hub.cad.positions()


@pytest.mark.parametrize("path", [(FAR_AWAY, FAR_AWAY - 500), (2500, 1800), (900, 500)])
def test_a_phone_from_elsewhere_never_becomes_the_rig(hub, path):
    answered(hub)
    key_up(hub)
    for north in path:
        at(hub, north)
    assert not responding(hub) and "E60" not in hub.cad.positions() and not asked(hub)


def test_never_over_a_status_a_person_set_and_never_backwards(hub):
    answered(hub)
    home(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "OS"})
    key_up(hub)
    leave(hub)
    assert status_of(hub.cad, "E60") == "OS" and not steps(hub)


def test_not_in_the_rig_takes_it_all_back(hub):
    answered(hub)
    home(hub)
    was = status_of(hub.cad, "E60")
    key_up(hub)
    leave(hub)
    assert responding(hub)
    hub.cad.rigs.not_in_rig(DEE, PD)
    hub.f.tied_out(DEE, "E60")
    hub.turn()
    assert status_of(hub.cad, "E60") == was and assignment(hub)["enroute_at"] is None and not steps(hub)


def test_the_newest_pick_counts(tmp_path):
    hub = signs(All(tmp_path))
    hub.yes(hub.cy, "phone-cy")
    inc = a_call(hub)
    county(hub, inc, "E59", "E60")
    pick(hub, inc, "E59", hub.cy, "phone-cy")
    hub.clock.t += 20
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20):
        hub.near_call(hub.cy, "phone-cy", north)
    key_up(hub, "E60")
    for north in (400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.turn()
    assert responding(hub, "E60") and not responding(hub, "E59")


def test_without_the_flag_nothing_changes(tmp_path):
    hub = tied(tmp_path)
    answered(hub)
    home(hub)
    key_up(hub)
    leave(hub)
    assert not responding(hub)


def test_until_it_is_the_rig_a_tied_phones_place_is_shown_to_nobody(hub):
    """Sharing from the answer is for this rule alone: nothing held for a map, no person on the way, no rig."""
    inc = empty(hub)
    pick(hub, inc, "E60", hub.dee, PD)
    mine = hub.f.my_tied_rig(hub.dee, PD)
    fits("MyRig", mine)
    assert hub.cad.rigs.sharing("E60").on and mine["share"]
    for north in (900, 20, 400):
        at(hub, north)
        assert hub.cad.positions() == {} and hub.f.people() == [] and hub.f.positions() == {}


def test_sharing_starts_at_the_answer_and_home_before_the_call_counts(hub):
    inc = empty(hub)
    pick(hub, inc, "E60", hub.dee, PD)
    at(hub, 20)                              # before the rig is on the call
    county(hub, inc, "E60")
    key_up(hub)
    leave(hub)
    assert responding(hub)


def test_the_last_known_place_is_proof_and_nothing_else(hub):
    before = hub.clock.t
    answered(hub)
    lat, lon = hub.home
    with pytest.raises(hub.cad.rigs.Refused):
        hub.cad.rigs.take({"lat": lat, "lon": lon, "at": before}, DEE, PD)
    assert hub.cad.positions() == {}
    key_up(hub)
    leave(hub)
    assert responding(hub)


def test_the_radio_is_read_once_by_time_and_only_for_a_phone_that_has_left(hub, monkeypatch):
    read, q = [], hub.cad.store.q
    monkeypatch.setattr(hub.cad.store, "q", lambda sql, *a: (read.append(sql) if "+rig != ''" in sql else None) or q(sql, *a))
    answered(hub)
    home(hub)
    key_up(hub)
    home(hub)
    assert read == []                        # at the firehouse: nothing to look up
    leave(hub)
    assert len(read) == 1
    sql, args = hub.f.radio.sql()
    with hub.cad.store.tx() as db:
        db.executemany("INSERT INTO radio_traffic (id, start, end, channel, rig, updated_at) VALUES (?, ?, ?, ?, ?, 0)",
                       [(f"old{n}", n, n + 1, "FG1", f"E{n % 40}") for n in range(20000)])
        db.execute("ANALYZE")
    plan = " ".join(r["detail"] for r in q("EXPLAIN QUERY PLAN " + sql, (0.0, 1.0, *args)))
    print("PLAN", plan)
    assert "radio_traffic_start" in plan and "start>? AND start<?" in plan, plan


def test_nobody_with_a_pick_reads_no_radio(hub, monkeypatch):
    read, q = [], hub.cad.store.q
    monkeypatch.setattr(hub.cad.store, "q", lambda sql, *a: (read.append(sql) if "+rig != ''" in sql else None) or q(sql, *a))
    inc = empty(hub)
    county(hub, inc, "E60")
    for north in (20, 400, 700):
        at(hub, north)
    assert read == []


# -- the second look ---------------------------------------------------------------------------------------------


def last_known(hub, at_time):
    lat, lon = hub.home
    with pytest.raises(hub.cad.rigs.Refused):
        hub.cad.rigs.take({"lat": lat, "lon": lon, "at": at_time}, DEE, PD)


@pytest.mark.parametrize("path", [(3000, 2500), (900, 500)])
def test_a_last_known_place_then_a_phone_coming_in_is_no_departure(hub, path):
    before = hub.clock.t
    answered(hub)
    last_known(hub, before)
    hub.clock.t += 240
    key_up(hub)
    for north in path:
        at(hub, north)
    assert not responding(hub) and "E60" not in hub.cad.positions()


def test_a_long_silence_then_a_fix_far_off_is_no_departure(hub):
    answered(hub)
    home(hub)
    hub.clock.t += 600
    key_up(hub)
    at(hub, 6000)
    at(hub, 6500)
    assert not responding(hub) and "E60" not in hub.cad.positions()


def test_seen_at_home_before_the_call_is_cancelled_by_a_fix_away_and_is_the_picks(hub):
    inc = empty(hub)
    pick(hub, inc, "E60", hub.dee, PD)
    at(hub, 20)
    assert hub.cad.rigs._early
    at(hub, 400)
    assert not hub.cad.rigs._early
    at(hub, 20)
    hub.clock.t += 5
    pick(hub, inc, "E60", hub.dee, PD)       # answered again: what was seen was the other answer's
    county(hub, inc, "E60")
    key_up(hub)
    leave(hub)
    assert not responding(hub)


def test_the_rig_left_long_before_the_phone_did(hub):
    answered(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.clock.t += 240
    home(hub)
    key_up(hub)
    leave(hub)
    assert "E60" not in hub.cad.positions() and not steps(hub)


def test_only_their_own_no_takes_it_back_and_it_marks_nothing_a_persons(hub, monkeypatch):
    inc = answered(hub)
    home(hub)
    key_up(hub)
    leave(hub)
    e60 = uid(hub.cad, "E60")
    with monkeypatch.context() as m:
        m.setattr(hub.f, "_another_in", lambda who, unit: False)
        hub.f.not_in_step("another", e60, inc["id"])
    assert responding(hub)
    with monkeypatch.context() as m:
        m.setattr(hub.f, "_another_in", lambda who, unit: True)
        hub.f.not_in_step(str(person(hub.cad, DEE)), e60, inc["id"])
    assert responding(hub)
    hub.f.not_in_step(str(person(hub.cad, DEE)), e60, inc["id"])
    assert not responding(hub) and not hub.cad.store.q("SELECT * FROM manual_edits WHERE field = 'unit:E60'")


def test_a_yes_alone_shows_no_place_with_the_flag_off_either(tmp_path):
    """A yes given while the rig was out, its en route then taken back: the yes alone shows nothing."""
    hub = tied(tmp_path)
    inc = empty(hub)
    county(hub, inc, "E60")
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    hub.clock.t += 400                       # long before the phone: not left with it
    home(hub)
    leave(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    with hub.cad.store.tx() as db:
        db.execute("UPDATE assignments SET enroute_at = NULL")
    at(hub, 900)
    at(hub, 1200)
    assert "E60" not in hub.cad.positions()


COLD_OR_OLD = [None, ({"people": {}}, None, -1e9)]       # no copy in memory yet, or one due to be read again


@pytest.mark.parametrize("kept", COLD_OR_OLD)
def test_the_firehouse_report_is_never_a_read_of_the_store(hub, monkeypatch, kept):
    read = []
    monkeypatch.setattr(hub.r, "blob", object())
    monkeypatch.setattr(hub.r, "_cache", kept)
    monkeypatch.setattr(hub.r, "_state", lambda: read.append(1) or {"people": {}})
    assert hub.r.house_of(person(hub.cad, DEE)) is None and not read


def test_a_fix_at_home_replaces_never_seen(hub):
    answered(hub)
    key_up(hub)
    at(hub, 400)
    at(hub, 700)
    assert asked(hub)
    home(hub)
    key_up(hub)
    leave(hub)
    assert responding(hub)


def test_a_radio_log_that_cant_be_read_leaves_the_countys_rule(hub, monkeypatch):
    said = []
    monkeypatch.setattr(hub.cad, "log", said.append)
    monkeypatch.setattr(hub.f.radio, "call", lambda *a: 1 / 0)
    answered(hub)
    home(hub)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    leave(hub)
    assert "E60" in hub.cad.positions() and len([x for x in said if "can't be read" in x]) == 1


@pytest.mark.parametrize("heard", [True, False])
def test_one_line_in_the_log_for_a_departure(hub, monkeypatch, heard):
    said = []
    monkeypatch.setattr(hub.cad, "log", said.append)
    answered(hub)
    home(hub)
    if heard:
        key_up(hub)
    leave(hub)
    for north in (900, 1100, 1300, 1500, 1700):
        at(hub, north)
    got = [x for x in said if x.startswith("rig signs:")]
    assert len(got) == 1 and ("departure with a" if heard else "without the rig: no transmission") in got[0]
    assert not any(w in got[0] for w in ("E60", DEE, "Dee"))


def test_the_key_up_a_minute_and_more_before_rolling_counts(hub):
    answered(hub)
    home(hub)
    key_up(hub)
    home(hub, 6)
    leave(hub)
    assert responding(hub)


def test_the_fifteen_minutes_run_from_when_the_rig_was_put_on(hub):
    inc = empty(hub)
    hub.clock.t += 1200
    pick(hub, inc, "E60", hub.dee, PD)
    county(hub, inc, "E60")
    home(hub)
    key_up(hub)
    leave(hub)
    assert responding(hub)


def test_the_suggestion_offers_no_undo(hub, monkeypatch):
    inc = answered(hub)
    monkeypatch.setattr(hub.cad.auto, "mode", lambda: "pcfd")
    home(hub)
    key_up(hub)
    leave(hub)
    got = hub.cad.auto.decorate([{"id": inc["id"], "status": "active"}])[0]["auto"]["steps"]
    assert [s["undo"] for s in got if s["kind"] == "rig?"] == [False]


def test_a_tied_phone_stops_sharing_once_its_rig_is_back(hub):
    answered(hub)
    assert hub.cad.rigs.sharing("E60").on
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "AQ"})
    assert not hub.cad.rigs.sharing("E60").on


def test_in_the_rig_stops_being_asked(hub):
    answered(hub)
    home(hub)
    leave(hub)
    assert asked(hub)
    hub.clock.t += 1000
    assert not hub.cad.rigs.choice.tied_asks("E60")


def test_a_status_that_failed_is_tried_again(hub, monkeypatch):
    answered(hub)
    home(hub)
    key_up(hub)
    with monkeypatch.context() as m:
        m.setattr(hub.cad.auto, "_unit_step", lambda *a: 1 / 0)
        leave(hub)
    assert not responding(hub)
    hub.f.turn()
    assert responding(hub)


@pytest.mark.parametrize("kept", COLD_OR_OLD)
def test_a_stalled_store_never_holds_the_lock_the_cad_takes(hub, monkeypatch, kept):
    stalled = threading.Event()

    class Stalled:
        def get(self, *a, **kw):
            stalled.wait(5)
            raise OSError("stalled")

    answered(hub)
    monkeypatch.setattr(hub.r, "blob", Stalled())
    monkeypatch.setattr(hub.r, "_cache", kept)

    def fix():
        with contextlib.suppress(Exception):
            place(hub, 400)

    phone = threading.Thread(target=fix, daemon=True)
    phone.start()
    phone.join(1)
    free = hub.cad.rigs._home.acquire(timeout=1)          # as the CAD does when a unit clears
    if free:
        hub.cad.rigs._home.release()
    stalled.set()
    phone.join(10)
    assert free


# -- the second look, again --------------------------------------------------------------------------------------


@pytest.mark.parametrize("every", [30, 45, 60])
@pytest.mark.parametrize("part", [0, 1, 2, 3, 4])
def test_a_key_up_forty_seconds_before_rolling_counts_whenever_the_phone_reports(hub, every, part):
    """In the house; the rig says so, rolls 40 s later at about 20 mph; the phone reports on its own clock."""
    answered(hub)
    start = hub.clock.t + 10
    roll, said, keyed = start + 200, start + 160, False
    lat, lon = hub.home
    t = start + every * part / 5
    while t < roll + 4 * every:
        if not keyed and t >= said:
            hub.clock.t, keyed = said, True
            key_up(hub, after=0)
        hub.clock.t = t
        north = 20 + max(0.0, t - roll) * 9
        with contextlib.suppress(Exception):
            hub.cad.rigs.take({"lat": lat + north / 111_000, "lon": lon, "at": t}, DEE, PD)
        hub.turn()
        t += every
    assert responding(hub)


@pytest.mark.parametrize("gone", ["keyed up", "en route"])
def test_who_got_to_the_firehouse_after_the_rig_is_not_it_by_the_radio(hub, gone):
    answered(hub)
    at(hub, 900)
    if gone == "en route":
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
        hub.clock.t += 40
    else:
        key_up(hub, after=5)
    at(hub, 20)
    if gone == "en route":
        key_up(hub)                          # from the road
    leave(hub)
    assert "E60" not in hub.cad.positions() and not steps(hub)


@pytest.mark.parametrize("by", ["county", "radio"])
def test_not_in_the_rig_keeps_a_responding_the_county_or_radio_has(hub, by):
    inc = answered(hub)
    home(hub)
    key_up(hub)
    leave(hub)
    with hub.cad.store.tx() as db:
        if by == "county":
            db.execute("UPDATE auto_incidents SET seen = ? WHERE incident_id = ?",
                       (json.dumps({"units": ["E60"], "unit_times": {"E60": {"responding": hub.clock.t}}}), inc["id"]))
        else:
            db.execute("INSERT INTO status_hints (traffic_id, unit, unit_id, status, intent, who, heard_at, created_at, expires_at) "
                       "VALUES ('t1', 'E60', ?, 'RS', 'enroute', 'talker', ?, 0, 0)",
                       (uid(hub.cad, "E60"), hub.clock.t))
    hub.cad.rigs.not_in_rig(DEE, PD)
    hub.f.tied_out(DEE, "E60")
    assert responding(hub)


def test_a_failed_status_is_not_written_after_not_in_the_rig(hub, monkeypatch):
    answered(hub)
    home(hub)
    key_up(hub)
    with monkeypatch.context() as m:
        m.setattr(hub.cad.auto, "_unit_step", lambda *a: 1 / 0)
        leave(hub)
    hub.cad.rigs.not_in_rig(DEE, PD)
    hub.f.tied_out(DEE, "E60")
    hub.f.turn()
    assert not responding(hub)


def test_a_failed_status_is_given_up_after_three_minutes(hub, monkeypatch):
    answered(hub)
    home(hub)
    key_up(hub)
    with monkeypatch.context() as m:
        m.setattr(hub.cad.auto, "_unit_step", lambda *a: 1 / 0)
        leave(hub)
    hub.clock.t += 200
    hub.f.turn()
    assert not responding(hub)


def test_a_yes_is_kept_when_the_rig_goes_out_with_them_far_off(tmp_path):
    hub = signs(All(tmp_path))
    hub.yes(hub.cy, "phone-cy")
    inc = a_call(hub)
    county(hub, inc, "E60")
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20, 400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.f.say(hub.cy, "phone-cy", True)
    hub.near_call(hub.cy, "phone-cy", 3000)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for north in (3400, 3800):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.turn()
    assert "E60" in hub.cad.positions()


def test_when_both_riders_say_no_the_last_no_takes_it_back(hub, monkeypatch):
    inc = answered(hub)
    home(hub)
    key_up(hub)
    leave(hub)
    hub.cad.rigs.not_in_rig(DEE, PD)
    with monkeypatch.context() as m:
        m.setattr(hub.f, "_another_in", lambda who, unit: True)
        hub.f.tied_out(DEE, "E60")
    assert responding(hub)
    hub.f.not_in_step("the other rider", uid(hub.cad, "E60"), inc["id"])
    assert not responding(hub)


# -- the last look -----------------------------------------------------------------------------------------------


def restart(hub):
    """What a restart of the hub forgets."""
    hub.f._strayed.clear()
    hub.f._moving.clear()
    for runs in (hub.f._runs, hub.cad.rigs._runs):
        for held in (runs.first, runs.last_near, runs.away, runs.first_metres):
            held.clear()


def again(hub, inc, said, who, phone):
    """A new answer: "arrived", or "to the station" sent once more."""
    if said == "arrived":
        hub.answer(inc, status="arrived", who=who, phone=phone, turn=False)
    else:
        pick(hub, inc, "E60", who, phone)


@pytest.mark.parametrize("between", ["arrived", "station", "restart"])
@pytest.mark.parametrize("gone", ["keyed up", "en route"])
def test_a_late_comer_stays_one_through_a_new_answer_or_a_restart(hub, between, gone):
    inc = answered(hub)
    at(hub, 900)
    if gone == "en route":
        hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
        hub.clock.t += 40
    else:
        key_up(hub, after=5)
    at(hub, 20)
    hub.clock.t += 5
    if between == "restart":
        restart(hub)
    else:
        again(hub, inc, between, hub.dee, PD)
    home(hub)
    if gone == "en route":
        key_up(hub)
    leave(hub)
    assert "E60" not in hub.cad.positions() and not steps(hub)


@pytest.mark.parametrize("between", ["arrived", "station", "restart"])
def test_an_untied_late_comer_too(tmp_path, between):
    hub = signs(All(tmp_path))
    hub.yes(hub.cy, "phone-cy")
    inc = a_call(hub)
    county(hub, inc, "E60")
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    hub.near_call(hub.cy, "phone-cy", 900)
    key_up(hub, after=5)
    hub.near_call(hub.cy, "phone-cy", 20)
    if between == "restart":
        restart(hub)
    else:
        again(hub, inc, between, hub.cy, "phone-cy")
    for north in (20, 20, 400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.turn()
    assert not responding(hub) and "E60" not in hub.cad.positions()


def test_one_stray_fix_is_not_coming_from_away(hub):
    answered(hub)
    home(hub)
    key_up(hub)                              # (and one wild fix while still in the house)
    at(hub, 420)
    home(hub)
    leave(hub)
    assert responding(hub)


def test_two_fixes_away_are(hub):
    answered(hub)
    home(hub)
    at(hub, 420)
    at(hub, 430)
    key_up(hub)
    home(hub)
    leave(hub)
    assert not responding(hub)


def test_an_old_yes_is_asked_again_when_the_rig_goes_out_much_later(hub):
    answered(hub)
    home(hub)
    leave(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    at(hub, 3000)
    hub.clock.t += 1200
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    at(hub, 3400)
    at(hub, 3800)
    assert "E60" not in hub.cad.positions() and asked(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    at(hub, 4200)
    at(hub, 4400)
    assert "E60" in hub.cad.positions()


def test_an_old_yes_of_an_untied_phone_too(tmp_path):
    hub = signs(All(tmp_path))
    hub.yes(hub.cy, "phone-cy")
    inc = a_call(hub)
    county(hub, inc, "E60")
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20, 400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.f.say(hub.cy, "phone-cy", True)
    hub.near_call(hub.cy, "phone-cy", 3000)
    hub.clock.t += 1200
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for north in (3400, 3800):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.turn()
    assert "E60" not in hub.cad.positions()
    hub.f.say(hub.cy, "phone-cy", True)
    hub.near_call(hub.cy, "phone-cy", 4200)
    assert "E60" in hub.cad.positions()


def test_an_earlier_calls_mark_is_not_another_phone_in_the_rig(hub):
    inc = answered(hub)
    e60 = uid(hub.cad, "E60")
    home(hub)
    key_up(hub)
    leave(hub)
    assert hub.f._another_in("me", e60)
    hub.cad.unit_status(e60, {"status": "AQ"})
    hub.clock.t += 7200
    later = a_call(hub)
    county(hub, later, "E60")
    assert later["id"] != inc["id"] and not hub.f._another_in("me", e60)


def picked_e59_coming_from_away(tmp_path, first="E59"):
    """Two rigs of one firehouse; Cy drives in for one of them, after E60 has keyed up and gone."""
    hub = signs(All(tmp_path))
    hub.yes(hub.cy, "phone-cy")
    hub.cad.unit_station(uid(hub.cad, "E59"), {"station": "PCFD Headquarters"})
    inc = a_call(hub)
    county(hub, inc, "E59", "E60")
    pick(hub, inc, first, hub.cy, "phone-cy")
    hub.near_call(hub.cy, "phone-cy", 900)
    key_up(hub, "E60", after=5)
    hub.near_call(hub.cy, "phone-cy", 20)
    return hub, inc


def on_to(hub, inc, *units):
    for unit in units:
        hub.clock.t += 5
        pick(hub, inc, unit, hub.cy, "phone-cy")
    for north in (20, 20):
        hub.near_call(hub.cy, "phone-cy", north)


def drive_off(hub, unit=None):
    if unit:
        key_up(hub, unit)
    for north in (400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    hub.turn()


@pytest.mark.parametrize("picks", [("E60",), ("E59", "E60")])
def test_coming_in_for_one_rig_does_not_make_them_one_that_had_left(tmp_path, picks):
    hub, inc = picked_e59_coming_from_away(tmp_path)
    on_to(hub, inc, *picks)
    drive_off(hub)
    assert not responding(hub, "E60") and "E60" not in hub.cad.positions()


def test_back_to_the_rig_they_missed_is_still_refused(tmp_path):
    hub, inc = picked_e59_coming_from_away(tmp_path, first="E60")
    on_to(hub, inc, "E59", "E60")
    drive_off(hub)
    assert not responding(hub, "E60") and "E60" not in hub.cad.positions()


def test_missed_one_rig_and_went_with_the_next(tmp_path):
    hub, inc = picked_e59_coming_from_away(tmp_path, first="E60")
    on_to(hub, inc, "E59")
    drive_off(hub, "E59")
    assert responding(hub, "E59") and "E59" in hub.cad.positions()


# -- what the app is told of a tied phone (#1482) --------------------------------------------------------------------


def told(hub):
    return hub.f.tied_state("E60", DEE, PD)


def test_a_tied_phone_is_told_its_phase_as_a_picked_one(hub):
    answered(hub)
    assert told(hub) == {"phase": "on_way"}
    home(hub)
    assert told(hub) == {"phase": "at_firehouse"}
    leave(hub)
    assert told(hub) == {"phase": "left"}
    home(hub)
    assert told(hub) == {"phase": "at_firehouse"}                          # back: it has not left
    leave(hub)
    key_up(hub, after=1)
    at(hub, 900)
    assert responding(hub) and told(hub) == {"phase": "in_rig"}
    fits("MyRig", hub.f.my_tied_rig(hub.dee, PD))


def test_home_before_the_rig_is_on_the_call_is_at_the_firehouse(hub):
    inc = empty(hub)
    pick(hub, inc, "E60", hub.dee, PD)
    home(hub)
    assert told(hub) == {"phase": "at_firehouse"}


def test_a_yes_before_the_rig_responds_is_said_to_stand_and_only_so_long(hub):
    answered(hub)
    home(hub)
    leave(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    assert told(hub) == {"phase": "left", "yes_kept": True}
    fits("MyRig", hub.f.my_tied_rig(hub.dee, PD))
    hub.clock.t += rig.FOLLOW_ASK_S + 1
    assert "yes_kept" not in told(hub)


def test_a_yes_that_has_been_used_is_not_said_to_stand(hub):
    answered(hub)
    home(hub)
    leave(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    for north in (900, 1200):
        at(hub, north)
    assert told(hub) == {"phase": "in_rig"}


def test_a_picked_rigs_yes_is_said_to_stand_until_the_rig_responds(tmp_path):
    hub = signs(All(tmp_path))
    hub.yes(hub.cy, "phone-cy")
    inc = a_call(hub)
    county(hub, inc, "E60")
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20, 400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    assert "yes_kept" not in hub.f.my_rig(hub.cy, "phone-cy")
    hub.f.say(hub.cy, "phone-cy", True)
    mine = hub.f.my_rig(hub.cy, "phone-cy")
    assert mine["yes_kept"] is True
    fits("MyRig", mine)
    assert hub.near_call(hub.cy, "phone-cy", 900).get("yes_kept") is True
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "RS"})
    assert "yes_kept" not in hub.f.my_rig(hub.cy, "phone-cy")


def test_without_the_flag_a_tied_phone_is_told_nothing_new(tmp_path):
    hub = tied(tmp_path)
    answered(hub)
    home(hub)
    leave(hub)
    hub.cad.rigs.choose_phone(DEE, PD)
    assert told(hub) == {}
    assert not any("gone" in m for m in hub.cad.rigs._marks().values())


def test_the_position_answer_and_my_rig_carry_the_phase(hub):
    answered(hub)
    home(hub)
    v1 = V1(switches=Switches(lambda: True, lambda: {"rigs": True, "reads": True, "responders": True,
                                                     "rig_choice": True, "response_location": True}),
            cad=hub.cad, resolver=lambda h: Principal(PD, DEE), limits=Limits(clock=lambda: 1.0), log=hub.log.append)

    def put(path, body):
        status, out, _, _ = v1.respond("PUT", path, "", {}, read=lambda n: json.dumps(body).encode())
        assert status == 200, out
        return json.loads(out)

    hub.clock.t += 10
    lat, lon = hub.home
    got = put("/api/v1/me/rig/position", {"fixes": [{"lat": lat + 20 / 111_000, "lon": lon, "age_s": 0}]})
    assert got["phase"] == "at_firehouse"
    fits("RigFixResult", got)
    assert put("/api/v1/me/rig/phone", {"in_rig": True})["my_rig"]["phase"] == "at_firehouse"


def crew(hub, email=CY):
    """Cy is crew: an officer, so asked for his location, with no rig on his drivers list (#1678)."""
    with hub.cad.store.tx() as db:
        db.execute("UPDATE operators SET rigs = '' WHERE email = ?", (email,))
    assert hub.r.rigs.located(hub.cy)


@pytest.mark.parametrize("mode", ["60control", "pcfd"])
def test_crew_alone_in_the_rig_gives_a_place_and_no_status(hub, monkeypatch, mode):
    """#1678: all the signs, from a phone whose person does not drive the rig: no status, nothing to the dispatcher."""
    monkeypatch.setattr(hub.cad.auto, "mode", lambda: mode)
    hub.yes(hub.cy, "phone-cy")
    crew(hub)
    inc = empty(hub)
    county(hub, inc, "E60")
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20):
        hub.near_call(hub.cy, "phone-cy", north)
    key_up(hub)
    for north in (400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    assert not responding(hub) and not steps(hub) and assignment(hub)["enroute_at"] is None
    assert not hub.cad.store.q("SELECT 1 AS x FROM auto_steps WHERE kind = 'rig?'")
    assert "E60" in hub.cad.positions()                                # their phone is still the rig's place


@pytest.mark.parametrize("mode", ["60control", "pcfd"])
def test_with_a_driver_in_the_rig_only_the_drivers_phone_sets_the_status(hub, monkeypatch, mode):
    monkeypatch.setattr(hub.cad.auto, "mode", lambda: mode)
    hub.yes(hub.cy, "phone-cy")
    crew(hub)
    inc = answered(hub)
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20):
        at(hub, north)
        hub.near_call(hub.cy, "phone-cy", north)
    key_up(hub)
    for north in (400, 700):
        hub.near_call(hub.cy, "phone-cy", north)                      # crew first
    assert not responding(hub) and not steps(hub)
    for north in (400, 700):
        at(hub, north)
    said = hub.cad.store.q("SELECT ref FROM auto_steps WHERE source = 'rig' AND kind IN ('status', 'rig?')")
    assert [s["ref"].partition(":")[2] for s in said] == [hub.dee]
    assert responding(hub) is (mode == "60control")
    assert hub.f._mark((hub.cy, "phone-cy"))["in_rig"]                  # crew is in it too
    hub.f.not_in_step(hub.dee, uid(hub.cad, "E60"), inc["id"])          # crew's phone doesn't hold what Dee takes back
    if mode == "60control":
        assert not responding(hub)


@pytest.mark.parametrize("who", ["crew", "a driver"])
def test_a_crew_phones_place_confirms_no_status_from_the_radio(hub, who):
    """A rig's place at the scene confirms "on scene" heard on the radio (#1614): a driver's phone's, never crew's."""
    hub.yes(hub.cy, "phone-cy")
    if who == "crew":
        crew(hub)
    inc = empty(hub)
    county(hub, inc, "E60")
    pick(hub, inc, "E60", hub.cy, "phone-cy")
    for north in (20, 20):
        hub.near_call(hub.cy, "phone-cy", north)
    key_up(hub)
    for north in (400, 700):
        hub.near_call(hub.cy, "phone-cy", north)
    assert "E60" in hub.cad.positions()
    reach = hub.cad.auto.talking._reach(Riding("E60", inc["id"], hub.clock.t, hub.clock.t, None),
                                        {"unit_id": uid(hub.cad, "E60")})
    assert (reach.live_m is None) is (who == "crew")
