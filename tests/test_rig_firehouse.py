"""A phone stands for its rig only once it has been at the firehouse (#1384). Invented people and made-up points."""
import threading

import pytest

from sizeup.cad import rigs
from tests.test_rig_location import (PHONE, RIG, TAB, call, clear_call, make, marker, refused, uid)

FAR = {"lat": 40.7000, "lon": -74.0100}                # far out of the district


@pytest.fixture(autouse=True)
def no_slack(monkeypatch):
    monkeypatch.setattr(rigs, "EARLY_SLACK_S", 0.0)


@pytest.fixture
def cad(tmp_path):
    return make(tmp_path)


def house(c, name="PCFD Headquarters"):
    lon, lat = next(f["ll"] for f in c.firehouses if f["name"] == name)
    return {"lat": lat, "lon": lon}


def send(c, clock, where, device=TAB, step=10):
    """True: kept; else the refusal's code."""
    clock.t += step
    try:
        c.rigs.take({**where, "at": clock.t}, RIG, device)
    except rigs.FixRefused as e:
        return e.code
    return True


def at_house(c, clock, **kw):
    return [send(c, clock, house(c), **kw) for _ in range(2)]


def status(c, name, code):
    c.unit_status(uid(c, name), {"status": code})


def out(c):
    status(c, "E60", "RS")                              # en route


def ride(c, clock, **kw):
    """Two fixes away from the firehouse."""
    return [send(c, clock, FAR, **kw) for _ in range(2)]


def counting(c, clock, **kw):
    at_house(c, clock, **kw)
    out(c)
    assert ride(c, clock, **kw) == ["not_at_station", True]


def test_far_from_the_district_the_phone_is_never_the_rig(cad):
    c, clock = cad
    call(c, "E60")
    nxt = c.create({"type": "STRU", "address": "1 Test St", "lat": 41.0005, "lon": -73.6700, "operator": "x"})

    def looks():
        m = marker(c, "E60")
        units = c.recommend(nxt["id"], {})["units"]
        return (m["place"], m.get("lat"), m.get("lon"), m.get("source")), units

    before = looks()
    for _ in range(3):
        assert send(c, clock, FAR) == "not_at_station"
    assert c.rigs.sharing("E60").on                     # the app goes on sending
    assert c.rigs.positions() == {} and c.positions() == {} and looks() == before
    out(c)
    for _ in range(3):
        assert send(c, clock, FAR) == "not_at_station"
    m = marker(c, "E60")
    assert m["place"] != "position" and m.get("source") != "rig-login" and c.rigs.positions() == {}
    assert all("live position" not in u["reason"] for u in c.recommend(nxt["id"], {})["units"])


def test_neither_use_this_phone_nor_in_the_rig_replaces_it(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    c.rigs.not_in_rig(RIG, TAB)
    c.rigs.choose_phone(RIG, TAB)
    assert send(c, clock, FAR) == "not_at_station" and c.rigs.positions() == {}


@pytest.mark.parametrize("order", ["en route first", "en route after"])
def test_leaves_with_the_rig(cad, order):
    c, clock = cad
    call(c, "E60")
    assert at_house(c, clock) == ["not_at_station"] * 2      # nothing served at the firehouse
    assert c.rigs.positions() == {}
    if order == "en route first":
        out(c)
    assert send(c, clock, FAR) == "not_at_station"           # one fix away is not leaving
    assert send(c, clock, FAR) == ("not_at_station" if order == "en route after" else True)
    if order == "en route after":
        clock.t += 60
        out(c)
        assert send(c, clock, FAR) is True
    assert c.rigs.positions()["E60"]["lat"] == FAR["lat"]


def test_arrives_after_the_rig_left(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    clock.t += 30
    assert at_house(c, clock) == ["not_at_station"] * 2
    assert ride(c, clock) == ["not_at_station"] * 2 and c.rigs.positions() == {}


def test_stays_behind(cad):
    c, clock = cad
    call(c, "E60")
    at_house(c, clock)
    out(c)
    for _ in range(12):
        assert send(c, clock, house(c), step=30) == "not_at_station"
    assert c.rigs.positions() == {}
    assert ride(c, clock) == ["not_at_station"] * 2          # then drives home: never


def test_leaves_in_their_own_car_long_before_the_rig(cad):
    c, clock = cad
    call(c, "E60")
    at_house(c, clock)
    assert ride(c, clock) == ["not_at_station"] * 2
    clock.t += rigs.FOLLOW_WENT_OUT_S + 60
    out(c)
    assert ride(c, clock) == ["not_at_station"] * 2 and c.rigs.positions() == {}


def test_back_after_the_rig_left_and_off_again(cad):
    c, clock = cad
    call(c, "E60")
    at_house(c, clock)
    ride(c, clock)
    clock.t += rigs.FOLLOW_WENT_OUT_S + 60
    out(c)
    assert at_house(c, clock) == ["not_at_station"] * 2
    assert ride(c, clock) == ["not_at_station"] * 2


def test_a_departure_the_hub_did_not_see_does_not_count(cad):
    c, clock = cad
    call(c, "E60")
    at_house(c, clock)
    out(c)
    clock.t += rigs.FOLLOW_GAP_S                             # silent as it left
    assert ride(c, clock) == ["not_at_station"] * 2


def test_the_persons_tap_once_the_rig_is_out(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    at_house(c, clock)                                       # late: never by itself
    clock.t += 5
    c.rigs.choose_phone(RIG, TAB)
    assert at_house(c, clock) == ["not_at_station"] * 2      # nothing served at the firehouse
    assert ride(c, clock) == ["not_at_station", True]


@pytest.mark.parametrize("when", ["before being seen", "before the rig is out"])
def test_a_tap_too_early_says_nothing(cad, when):
    c, clock = cad
    call(c, "E60")
    if when == "before being seen":
        out(c)
        c.rigs.choose_phone(RIG, TAB)
        at_house(c, clock)
    else:
        at_house(c, clock)
        c.rigs.choose_phone(RIG, TAB)
        ride(c, clock)
        clock.t += rigs.FOLLOW_WENT_OUT_S + 60
        out(c)
    assert ride(c, clock) == ["not_at_station"] * 2 and c.rigs.positions() == {}


def test_another_firehouse_counts_only_for_a_rig_with_none(cad):
    c, clock = cad
    other = next(f["name"] for f in c.firehouses if f["name"] != "PCFD Headquarters")
    call(c, "E60")
    out(c)
    assert [send(c, clock, house(c, other)) for _ in range(2)] == ["not_at_station"] * 2
    assert ride(c, clock) == ["not_at_station"] * 2


def test_a_rig_with_no_station_leaves_from_any_of_ours(cad):
    c, clock = cad
    other = next(f["name"] for f in c.firehouses if f["name"] != "PCFD Headquarters")
    c.unit_station(uid(c, "E60"), {"station": ""})
    call(c, "E60")
    assert [send(c, clock, house(c, other)) for _ in range(2)] == ["not_at_station"] * 2
    out(c)
    assert ride(c, clock) == ["not_at_station", True]


def test_it_holds_on_the_way_back_and_on_to_another_call(cad):
    c, clock = cad
    inc = call(c, "E60")
    counting(c, clock)
    clear_call(c, clock, inc)
    assert c.rigs.sharing("E60").reason == "returning" and send(c, clock, FAR) is True
    call(c, "E60")
    assert send(c, clock, FAR) is True


def test_a_return_without_the_mark_serves_nothing(cad):
    c, clock = cad
    inc = call(c, "E60")
    out(c)
    clear_call(c, clock, inc)
    assert c.rigs.sharing("E60").reason == "returning"
    assert send(c, clock, FAR) == "not_at_station" and c.rigs.positions() == {}


@pytest.mark.parametrize("how", ["quarters", "long after"])
def test_the_next_share_needs_the_firehouse_again(cad, how):
    """Also when nothing was sent or read while the last one ended."""
    c, clock = cad
    inc = call(c, "E60")
    counting(c, clock)
    clear_call(c, clock, inc)
    if how == "quarters":
        clock.t += 120
        status(c, "E60", "AV")
        status(c, "E60", "AQ")
    else:
        clock.t += rigs.RETURN_MAX_S + 60
    call(c, "E60")
    out(c)
    assert send(c, clock, FAR) == "not_at_station" and c.rigs.positions() == {}


@pytest.mark.parametrize("how", ["not in the rig", "another phone", "revoked", "switch", "tie"])
def test_what_drops_the_mark(cad, how):
    c, clock = cad
    call(c, "E60")
    counting(c, clock)
    device = TAB
    if how == "not in the rig":
        c.rigs.not_in_rig(RIG, TAB)
        c.rigs.choose_phone(RIG, TAB)
    elif how == "another phone":
        c.rigs.choose_phone(RIG, PHONE)
        device = PHONE
    elif how == "revoked":
        c.rigs.free_phone(RIG, TAB)
        c.rigs.choose_phone(RIG, TAB)
    else:
        from tests.test_rig_location import person, post
        clock.t += 1
        if how == "switch":
            post(c, action="set", key="on", value=False)
            clock.t += 1
            post(c, action="set", key="on", value=True)
        else:
            post(c, action="untie", id=person(c, RIG))
            post(c, action="tie", id=person(c, RIG), unit="E60")
            c.rigs.choose_phone(RIG, TAB)
    assert send(c, clock, FAR, device=device) == "not_at_station" and c.rigs.positions() == {}


def test_two_phones_each_is_seen_for_itself(cad):
    c, clock = cad
    call(c, "E60")
    assert at_house(c, clock) == ["not_at_station"] * 2
    out(c)
    assert at_house(c, clock, device=PHONE) == ["other_phone"] * 2
    c.rigs.choose_phone(RIG, PHONE)
    assert send(c, clock, FAR, device=PHONE) == "not_at_station"
    assert refused(c, {**FAR, "at": clock.t}) == "other_phone"


@pytest.mark.parametrize("when", ["at the firehouse", "gone before the hub could see it", "left, not yet en route",
                                  "counting"])
def test_a_handover_keeps_the_mark_and_no_place(tmp_path, when):
    c, clock = make(tmp_path)
    call(c, "E60")
    at_house(c, clock)
    if when == "left, not yet en route":
        ride(c, clock)
    if when == "counting":
        out(c)
        assert ride(c, clock)[-1] is True
    kept = c.store.meta_get(rigs.AT_KEY)
    assert '"lat"' not in kept and '"lon"' not in kept and str(FAR["lat"]) not in kept and f"{house(c)['lat']}" not in kept
    nxt, _ = make(tmp_path, clock=clock)
    assert nxt.rigs.positions() == {}
    if when == "at the firehouse":
        assert send(nxt, clock, house(nxt)) == "not_at_station"      # still there: seen again, then it leaves
    if when != "counting":
        out(nxt)
    got = ride(nxt, clock)
    assert got[-1] == ("not_at_station" if when == "gone before the hub could see it" else True)


def test_a_phone_that_does_not_count_ends_no_trip_home(cad):
    c, clock = cad
    inc = call(c, "E60")
    out(c)
    at_house(c, clock)                                       # came after the rig left
    clear_call(c, clock, inc)
    assert [send(c, clock, house(c)) for _ in range(3)] == ["not_at_station"] * 3
    assert c.rigs.sharing("E60").reason == "returning"
    assert c.store.meta_get(rigs.HOME_KEY) in (None, "", "{}") and c.rigs.positions() == {}


def test_on_scene_with_no_en_route_counts_only_by_the_tap(cad):
    c, clock = cad
    call(c, "E60")
    at_house(c, clock)
    status(c, "E60", "OL")
    assert ride(c, clock) == ["not_at_station"] * 2
    c.rigs.choose_phone(RIG, TAB)
    assert ride(c, clock) == ["not_at_station", True]


def test_an_en_route_time_entered_later_can_make_it_late(cad):
    c, clock = cad
    call(c, "E60")
    before = clock.t
    at_house(c, clock)
    assert ride(c, clock) == ["not_at_station"] * 2          # left, no en route yet
    with c.store.tx() as db:
        db.execute("UPDATE assignments SET enroute_at = ?", (before + 1,))       # ... it had gone before they got there
    c.store.state_rev += 1
    assert ride(c, clock) == ["not_at_station"] * 2 and c.rigs.positions() == {}


def test_a_fix_sent_again_late_is_not_a_second_one(cad):
    c, clock = cad
    call(c, "E60")
    clock.t += 10
    for later in (0.0, rigs.FOLLOW_BETWEEN_S - 1):
        clock.t += later
        with pytest.raises(rigs.FixRefused):
            c.rigs.take({**house(c), "at": clock.t}, RIG, TAB)
    assert c.store.meta_get(rigs.AT_KEY) in (None, "", "{}")


@pytest.mark.parametrize("how", ["not_in_rig", "free_phone", "choose_phone"])
def test_a_tap_while_a_fix_is_looked_at_is_not_undone_by_it(cad, monkeypatch, how):
    c, clock = cad
    call(c, "E60")
    at_house(c, clock)
    out(c)
    assert send(c, clock, FAR) == "not_at_station"           # the next one would count
    real, threads = c.rigs._mark_put, []

    def meanwhile(unit_id, mark):                            # the tap comes just before the write
        if not threads:
            device = PHONE if how == "choose_phone" else TAB
            threads.append(threading.Thread(target=getattr(c.rigs, how), args=(RIG, device)))
            threads[0].start()
            threads[0].join(0.5)                             # it gets further only if nothing holds it
        return real(unit_id, mark)

    monkeypatch.setattr(c.rigs, "_mark_put", meanwhile)
    send(c, clock, FAR)
    threads[0].join(10)
    assert not threads[0].is_alive()
    assert c.store.meta_get(rigs.AT_KEY) == "{}" and c.rigs.positions() == {}
