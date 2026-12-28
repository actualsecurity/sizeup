"""The streets under two spellings (sources.TWINS) at a hub's start: worked out while the hub stands by, or behind the
calls; never waited for by a call, a page, the state or the push look.

Synthetic only: made-up streets, numbers, places and times (tests/test_street_twins.py)."""

from __future__ import annotations

import sqlite3
import threading
from types import SimpleNamespace

import pytest

from sizeup import app as app_mod
from sizeup.cad import footprints
from sizeup.cad import lists as lists_mod
from sizeup.cad import sources as src
from sizeup.push import sources as push_sources
from tests.test_handover_overlap import hub_cfg
from tests.test_incident_sources import Rig
from tests.test_page_feed_score import paging_on
from tests.test_street_only import feed_event, open_incidents
from tests.test_street_twins import ONE_RIG, build

WAIT = 60                                 # only how long a hang takes to fail


class Held:
    """The gazetteer, its ground questions held up until `go`; how many times each was asked."""

    def __init__(self, gaz, held: bool = True):
        self.gaz, self.asked, self.began, self.go = gaz, 0, threading.Event(), threading.Event()
        self.streets_by_town, self.address_points, self.streets = gaz.streets_by_town, gaz.address_points, gaz.streets
        if not held:
            self.go.set()

    def same_ground(self, *a) -> bool:
        self.asked += 1
        self.began.set()
        assert self.go.wait(WAIT)
        return self.gaz.same_ground(*a)


def in_time(fn):
    """fn() on a thread of its own: its answer; fails when it doesn't come back."""
    out, err = [], []

    def run() -> None:
        try:
            out.append(fn())
        except BaseException as e:  # noqa: BLE001 - raised here
            err.append(e)
    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(WAIT / 2)
    assert not th.is_alive(), "it waits for the twins"
    if err:
        raise err[0]
    return out[0]


@pytest.fixture
def gaz(tmp_path):
    return build(tmp_path / "gaz.sqlite")


@pytest.fixture(autouse=True)
def restore():
    old = src.STREETS, src.TWINS, src._UNINDEXED, src.TOWNS, src.TOWN_OF, src.TOWN_NAME, src.LISTED
    app_mod._WARM.clear()
    yield
    src.STREETS, src.TWINS, src._UNINDEXED, src.TOWNS, src.TOWN_OF, src.TOWN_NAME, src.LISTED = old
    app_mod._WARM.clear()


@pytest.fixture
def full(gaz):
    """TWINS as worked out in one go, with the lists file's towns."""
    L = lists_mod.load(None)
    src.set_towns(L.geo_town_order, L.geo_town_aliases)
    src.set_streets(gaz.streets_by_town(), gaz)
    want = src.STREETS, src.TWINS
    assert want[1]
    src.set_streets({})
    return want


def rig_on(tmp_path, ground, warm=None) -> Rig:
    rig = Rig(tmp_path)
    rig.cad.street_source, rig.cad.ground_source = ground.streets_by_town, ground
    rig.cad.sources.warm_twins = warm
    return rig


# -- nothing waits ---------------------------------------------------------------------------------------------------


def test_a_call_the_state_a_page_and_the_push_look_never_wait_for_the_twins(tmp_path, gaz, full):
    held = Held(gaz)
    rig = rig_on(tmp_path, held)
    try:
        a = in_time(lambda: feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60",), typ="INVEST/CO-NO"))
        assert held.began.wait(WAIT)
        assert [i["id"] for i in in_time(rig.cad.state)["incidents"]] == [a]
        alerts, failed = in_time(lambda: push_sources.current(rig.cad, rig.clock.t))
        assert [x.body for x in alerts if x.kind == "dispatch"] == ["21 Samplewood St, Port Chester"] and not failed
        rig.at(6)
        in_time(lambda: rig.page("p1", ONE_RIG.format("Samplewood Street")))      # the call's own spelling: joined
        assert paging_on(rig) == a and len(open_incidents(rig)) == 1
        assert src.STREETS == full[0] and src.TWINS == {}
    finally:
        held.go.set()
    rig.cad.sources.twins_thread.join(WAIT)
    assert src.TWINS == full[1] and src.same_place("21 Samplewood St", "21 Samplewoode St")


def test_a_page_in_the_other_spelling_meanwhile_is_joined_when_the_county_changes_the_call(tmp_path, gaz):
    held = Held(gaz)
    rig = rig_on(tmp_path, held)
    try:
        a = in_time(lambda: feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60",), typ="INVEST/CO-NO"))
        rig.at(6)
        in_time(lambda: rig.page("p1", ONE_RIG.format("Samplewoode Street")))
        assert len(open_incidents(rig)) == 2                          # as before there were twins
    finally:
        held.go.set()
    rig.cad.sources.twins_thread.join(WAIT)
    rig.at(30)
    assert feed_event(rig, "A1", "21 SAMPLEWOOD ST PORT_CHESTER", ("E60", "L31"), typ="INVEST/CO-NO") == a
    assert paging_on(rig) == a and [i["id"] for i in open_incidents(rig)] == [a]


def test_two_threads_at_a_start_work_them_out_once(tmp_path, gaz, full):
    count = Held(gaz, held=False)
    src.set_streets(gaz.streets_by_town(), count)
    once, count.asked = count.asked, 0
    rig = rig_on(tmp_path, count)
    go = threading.Barrier(4)
    ths = [threading.Thread(target=lambda: (go.wait(WAIT), rig.cad.sources.load_streets())) for _ in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(WAIT)
    rig.cad.sources.twins_thread.join(WAIT)
    assert count.asked == once and src.TWINS == full[1]


def test_twins_that_fail_leave_the_street_lists(tmp_path, gaz, full):
    def broken(*a):
        raise ValueError("21 Samplewood St")
    ground = SimpleNamespace(streets_by_town=gaz.streets_by_town, same_ground=broken)
    rig = rig_on(tmp_path, ground)
    said: list[str] = []
    rig.cad.sources.log = said.append
    rig.cad.sources.load_streets()
    rig.cad.sources.twins_thread.join(WAIT)
    assert src.STREETS == full[0] and src.TWINS == {} and said == ["incident sources: street twins: ValueError"]


# -- another list ----------------------------------------------------------------------------------------------------


def test_an_older_slower_calculation_never_replaces_a_newer_lists_twins(gaz, full):
    held = Held(gaz)
    old = src.set_streets(gaz.streets_by_town(), held, background=True)
    try:
        assert held.began.wait(WAIT)
        newer = {t: [n for n in names if "Pretend" not in n] for t, names in gaz.streets_by_town().items()}
        src.set_streets(newer, gaz)
        lists, twins = src.STREETS, src.TWINS
        assert twins and twins != full[1]
    finally:
        held.go.set()
    old.join(WAIT)
    assert src.STREETS is lists and src.TWINS is twins


def test_a_new_list_never_has_the_old_ones_twins(gaz, full):
    src.set_streets(gaz.streets_by_town(), gaz)
    assert src.TWINS
    held = Held(gaz)
    th = src.set_streets(gaz.streets_by_town(), held, background=True)
    try:
        assert held.began.wait(WAIT) and src.TWINS == {}
    finally:
        held.go.set()
    th.join(WAIT)
    assert src.TWINS == full[1]


# -- the standby's ---------------------------------------------------------------------------------------------------


def test_the_standbys_twins_are_the_computed_ones_and_not_worked_out_again(tmp_path, gaz, full):
    count = Held(gaz, held=False)
    warm = src.warm_twins(gaz.streets_by_town(), count)
    assert src.STREETS == {} and warm[3] == full[1]                    # nothing put in place by the warm-up
    count.asked = 0
    rig = rig_on(tmp_path, count, warm)
    rig.cad.sources.load_streets()
    assert (src.STREETS, src.TWINS) == full                            # at once: no thread to wait for
    assert count.asked == 0 and rig.cad.sources.twins_thread is None and rig.cad.sources.warm_twins is None


def test_another_gazetteers_or_other_streets_twins_are_not_used(tmp_path, gaz, full):
    warm = src.warm_twins(gaz.streets_by_town(), gaz)
    (tmp_path / "b").mkdir()
    other = build(tmp_path / "b" / "gaz.sqlite")
    fewer = {t: names[:-1] for t, names in gaz.streets_by_town().items()}
    for by_town, ground in ((other.streets_by_town(), other), (fewer, gaz)):
        th = src.set_streets(by_town, ground, warm, background=True)
        assert th is not None
        th.join(WAIT)
        assert src.TWINS and src.TWINS is not warm[3]


def test_the_warm_up_on_the_repos_gazetteer_is_what_the_app_uses(tmp_path, monkeypatch):
    cfg = hub_cfg(tmp_path, gis_layers=())
    before = sorted(p.name for p in tmp_path.rglob("*"))
    app_mod.prewarm(cfg)

    def no_database(*a, **k):
        raise AssertionError("a database opened in the warm-up")
    with monkeypatch.context() as m:
        m.setattr(sqlite3, "connect", no_database)
        assert app_mod.warm_matching(cfg).startswith("ready in ")
    assert sorted(p.name for p in tmp_path.rglob("*")) == before          # nothing written
    twins, addresses = app_mod._WARM["twins"][3], app_mod._WARM["addresses"]

    def again(*a, **k):
        raise AssertionError("made again")
    monkeypatch.setattr(src, "_find_twins", again)
    monkeypatch.setattr(footprints, "index_addresses", again)
    app = app_mod.make_app(cfg)
    try:
        app.cad.sources.load_streets()
        assert twins and src.TWINS is twins and app.cad.sources.twins_thread is None
        assert app.cad.footprints._addresses()[0] is addresses[1]
        assert "twins" not in app_mod._WARM and "addresses" not in app_mod._WARM
    finally:
        app.stop()


def test_the_takeover_cuts_the_warm_up_short(tmp_path, gaz):
    cfg = hub_cfg(tmp_path)
    app_mod._WARM["gaz"] = gaz
    assert app_mod.warm_matching(cfg, lambda: True).startswith("cut short by the takeover")
    assert set(app_mod._WARM) == {"gaz"}


def test_a_failed_warm_up_leaves_it_to_the_app(tmp_path, gaz, monkeypatch):
    def broken(*a):
        raise ValueError("21 Samplewood St")
    monkeypatch.setattr(gaz, "same_ground", broken)
    app_mod._WARM["gaz"] = gaz
    assert app_mod.warm_matching(hub_cfg(tmp_path)) == "incomplete (ValueError)"      # (its class only, never a street)
    assert set(app_mod._WARM) == {"gaz"}
    app_mod._WARM.clear()
    assert app_mod.warm_matching(hub_cfg(tmp_path)) == "nothing (no gazetteer)"


def test_the_address_points_are_indexed_once(tmp_path, gaz, monkeypatch):
    real, made = footprints.index_addresses, []
    monkeypatch.setattr(footprints, "index_addresses", lambda *a: (made.append(1), real(*a))[1])
    f = footprints.Footprints(SimpleNamespace())
    f.gaz = gaz
    f.warm_addr = (object(), None, {}, {})                               # another gazetteer's: not used
    go = threading.Barrier(4)
    ths = [threading.Thread(target=lambda: (go.wait(WAIT), f._addresses())) for _ in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(WAIT)
    assert len(made) == 1 and f._addr[0] is gaz and f._addresses()[1:] == real(gaz)[1:]
