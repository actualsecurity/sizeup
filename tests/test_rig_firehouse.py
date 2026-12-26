"""A phone stands for its rig only once it has been at the firehouse (#1384). Invented people and made-up points."""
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
    status(c, "E60", "OL")                              # on location (en route or on scene both count)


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


def test_at_the_firehouse_then_out(cad):
    c, clock = cad
    call(c, "E60")
    assert at_house(c, clock) == ["not_at_station"] * 2      # not en route yet: nothing served
    assert c.rigs.positions() == {}
    out(c)
    assert send(c, clock, FAR) is True
    assert c.rigs.positions()["E60"]["lat"] == FAR["lat"]


def test_one_fix_at_the_firehouse_or_two_apart_are_not_enough(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    for where in (house(c), FAR, house(c), FAR):
        assert send(c, clock, where) == "not_at_station"
    assert send(c, clock, house(c)) == "not_at_station"
    assert send(c, clock, house(c)) is True


def test_the_same_fix_sent_again_is_not_a_second_one(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    clock.t += 10
    for _ in range(2):
        with pytest.raises(rigs.FixRefused):
            c.rigs.take({**house(c), "at": clock.t}, RIG, TAB)


def test_first_seen_once_the_rig_is_already_out(cad):
    c, clock = cad
    call(c, "E60")
    out(c)
    assert at_house(c, clock) == ["not_at_station", True]


def test_another_firehouse_counts_only_for_a_rig_with_none(cad):
    c, clock = cad
    other = next(f["name"] for f in c.firehouses if f["name"] != "PCFD Headquarters")
    call(c, "E60")
    out(c)
    assert [send(c, clock, house(c, other)) for _ in range(2)] == ["not_at_station"] * 2
    c.unit_station(uid(c, "E60"), {"station": ""})
    clock.t += 60
    assert [send(c, clock, house(c, other)) for _ in range(2)] == ["not_at_station", True]


def test_it_holds_on_the_way_back_and_on_to_another_call(cad):
    c, clock = cad
    inc = call(c, "E60")
    at_house(c, clock)
    out(c)
    assert send(c, clock, FAR) is True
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
    at_house(c, clock)
    out(c)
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
    at_house(c, clock)
    out(c)
    assert send(c, clock, FAR) is True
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


@pytest.mark.parametrize("when", ["before en route", "counting"])
def test_a_handover_keeps_the_mark_and_no_place(tmp_path, when):
    c, clock = make(tmp_path)
    call(c, "E60")
    at_house(c, clock)
    if when == "counting":
        out(c)
        assert send(c, clock, FAR) is True
    kept = c.store.meta_get(rigs.AT_KEY)
    assert "lat" not in kept and str(FAR["lat"]) not in kept and f"{house(c)['lat']}" not in kept
    nxt, _ = make(tmp_path, clock=clock)
    assert nxt.rigs.positions() == {}
    if when == "before en route":
        out(nxt)
    assert send(nxt, clock, FAR) is True
