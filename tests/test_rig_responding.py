"""Whose phone is the rig, and responding from it (#1482, the `rig_signs` feature): all of the pick, the phone leaving
the firehouse and the rig's radio. Invented people and places."""
import pytest

from tests.test_chief_cars import a_call
from tests.test_rig_follow import FAR_AWAY, PD, DEE, All, empty, place, tied
from tests.test_rig_location import status_of, uid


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
    return hub.cad.rigs.choice.tied_asks("E60")


def steps(hub):
    return hub.cad.store.q("SELECT * FROM auto_steps WHERE source = 'rig' AND undone_at IS NULL")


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
