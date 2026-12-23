"""A page processed late (an outage's backfill, a re-transcription, a restart or failover) never makes a second card for
a call the feed has: (A) it aired before the feed's run ended, the incident is finished now; (B) a corrected reading of
the same page fixes its own card; (C) the same page id again, its monitor incident gone. And the opposite cases: a page
that aired after the run ended, a second alarm at the place, a second page, an accepted card: each still a card of its
own. Synthetic data only."""

from __future__ import annotations

from sizeup.cad import sources as src
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_incident_sources import PAGE, T0, Rig

OTHER_PLACE = ("Port Chester Fire Department, Engine 60, Ladder 31, respond to an activated fire alarm. 400 Sample Street. "
               "Time out 1432.")


def late_page(rig, pid, text, air, now=None, fresh=True):
    """A page that aired at `air`, processed at `now` (the rig's clock): the monitor's incident at its air time."""
    if now is not None:
        rig.clock.t = now
    if fresh:
        rig.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=lambda d: None)
    inc = rig.monitor.on_page(pid, ["Port Chester FD"], parse(text), at=air)
    return rig.cad.from_monitor(inc)


def finished(tmp_path, how="dismissed", ended=120, units=("E60", "L31")):
    """The feed's run at 12 Example Ave from T0, in service at T0+ended, its incident dismissed (untouched card the feed
    closed) or closed (a person worked it)."""
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=units, times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    if how == "closed":
        rig.cad.accept(a["id"], {"operator": "Lt. Test"})
    rig.at(ended + 5)
    rig.feed.change("A1", closed=True, times={"in_service": T0 + ended})
    rig.poll()
    if how == "closed":
        with rig.cad.store.tx() as db:
            db.execute("UPDATE incidents SET status = 'closed', closed_at = ? WHERE id = ?", (T0 + ended, a["id"]))
    assert rig.cad.store.incident(a["id"])["status"] == how
    return rig, a["id"]


def snapshot(rig, iid):
    st = rig.cad.store
    return (st.incident(iid)["status"], st.one("SELECT COUNT(*) AS n FROM assignments WHERE incident_id = ?", (iid,))["n"],
            [e["text"] for e in st.q("SELECT text FROM events WHERE incident_id = ? AND kind IN ('status', 'dispatch', "
                                     "'alarm', 'attach') ORDER BY id", (iid,))])


# -- A: the page aired before the run ended, processed after --------------------------------------------------------


import pytest


@pytest.mark.parametrize("how", ["dismissed", "closed"])
def test_a_page_that_aired_before_the_run_ended_joins_the_finished_incident(tmp_path, how):
    rig, a = finished(tmp_path, how)
    before = snapshot(rig, a)
    calls = []
    rig.cad.auto.on_page = lambda *x, **k: calls.append(x)           # 60 Control mode must never hear of it
    rig.cad._prealert_match = lambda *x, **k: calls.append(x)        # nor a pre-alert: no card was made
    got = late_page(rig, "p1", PAGE, T0 + 90, now=T0 + 3600)         # aired 90 s in, the run ended at 120 s
    assert got["id"] == a and len(rig.incidents()) == 1
    assert snapshot(rig, a) == before and not calls                  # never reopened, nothing dispatched
    rep = rig.cad.store.one("SELECT incident_id FROM source_reports WHERE source = ? AND ref = ?",
                            (src.PAGING, rig.monitor.incidents[0].id))
    assert rep["incident_id"] == a
    assert any(t.startswith("Page 14:31:30 attached") for t in rig.feed_lines(a))
    again = late_page(rig, "p1", PAGE, T0 + 90, now=T0 + 3700, fresh=False)      # delivered again: a no-op
    assert again["id"] == a and len(rig.incidents()) == 1 and snapshot(rig, a) == before
    assert len([t for t in rig.feed_lines(a) if t.startswith("Page 14:31:30 attached")]) == 1


def test_a_page_that_aired_after_the_run_ended_is_a_new_card(tmp_path):
    rig, a = finished(tmp_path, ended=120)
    got = late_page(rig, "p1", PAGE, T0 + 200, now=T0 + 3600)        # within 5 min of the dispatch, after the end
    assert got["id"] != a and len(rig.incidents()) == 2 and got["status"] == "queued"


def test_a_second_alarm_at_the_place_still_open_is_a_new_card(tmp_path):
    rig, a = finished(tmp_path, ended=300)
    rig.feed.put("B1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60",), times={"dispatched": T0 + 1000})
    rig.at(1010)
    rig.poll()
    b = [i for i in rig.incidents() if i["id"] != a][0]["id"]
    got = late_page(rig, "p1", PAGE, T0 + 100, now=T0 + 1100)        # aired in the first run, an open second alarm there
    assert got["id"] not in (a, b) and len(rig.incidents()) == 3
    assert snapshot(rig, a)[0] == "dismissed"


def test_a_second_page_for_a_finished_call_with_a_page_already_is_a_new_card(tmp_path):
    rig, a = finished(tmp_path, ended=300)
    assert late_page(rig, "p1", PAGE, T0 + 60, now=T0 + 600)["id"] == a
    got = late_page(rig, "p2", PAGE, T0 + 150, now=T0 + 700)         # a re-page: another alarm until a person says
    assert got["id"] != a and len(rig.incidents()) == 2


def test_another_place_never_joins_a_finished_incident(tmp_path):
    rig, a = finished(tmp_path, ended=300)
    got = late_page(rig, "p1", OTHER_PLACE, T0 + 60, now=T0 + 600)
    assert got["id"] != a and len(rig.incidents()) == 2


# -- B: a corrected reading of the same page fixes its own card ------------------------------------------------------


def reread(rig, pid, text):
    d = parse(text)
    rig.monitor.retext(pid, text, "done")
    inc = rig.monitor.reread(pid, d)
    return rig.cad.from_monitor(inc) if inc is not None else None


def feed_open(rig):
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    return rig.incidents()[0]["id"]


def placed(d, *tones):
    """A geocoder that confirms 12 Example Ave only."""
    ok = "example" in d.location.lower()
    return {"label": d.location, "confirmed": ok, "confidence": 0.9 if ok else 0.4}


def test_a_corrected_reading_of_the_same_page_joins_the_feed_incident(tmp_path):
    rig = Rig(tmp_path)
    rig.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=placed)
    a = feed_open(rig)
    rig.at(60)
    card = rig.page("p1", OTHER_PLACE)                               # misread: the page's own card, noted
    assert card["id"] != a and len(rig.incidents()) == 2
    assert reread(rig, "p1", PAGE)["id"] == a                        # the same page, read again: the feed's call
    assert rig.cad.store.incident(card["id"])["status"] == "dismissed"
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE source = ?", (src.PAGING,))["incident_id"] == a
    assert reread(rig, "p1", PAGE) is None                           # again: nothing to do


def test_a_corrected_reading_never_moves_an_accepted_card(tmp_path):
    rig = Rig(tmp_path)
    rig.monitor = IncidentStore({"Port Chester FD", "Rye Brook FD"}, geocode=placed)
    a = feed_open(rig)
    rig.at(60)
    card = rig.page("p1", OTHER_PLACE)
    rig.cad.accept(card["id"], {"operator": "Lt. Test"})
    got = reread(rig, "p1", PAGE)
    assert got["id"] == card["id"] and rig.cad.store.incident(card["id"])["status"] != "dismissed"
    assert rig.cad.store.one("SELECT incident_id FROM source_reports WHERE source = ?", (src.PAGING,))["incident_id"] == card["id"]


def test_a_corrected_reading_never_replaces_a_confirmed_location_with_an_unconfirmed_one():
    geo = {"label": "12 Example Ave", "confirmed": True, "confidence": 0.9, "lat": 1.0, "lon": 2.0}
    s = IncidentStore({"Port Chester FD"}, geocode=lambda d: geo if "example" in d.location else
                      {"label": "400 Sample St", "confirmed": False, "confidence": 0.5})
    inc = s.on_page("p1", ["Port Chester FD"], parse(PAGE), at=T0)
    assert inc.geo["confirmed"] and s.reread("p1", parse(OTHER_PLACE)) is None
    assert inc.location.lower().startswith("12 example") and inc.geo is geo


def test_a_better_reading_replaces_an_unconfirmed_one():
    s = IncidentStore({"Port Chester FD"}, geocode=lambda d: {"label": "x", "confirmed": "example" in d.location,
                                                             "confidence": 0.9 if "example" in d.location else 0.4})
    inc = s.on_page("p1", ["Port Chester FD"], parse(OTHER_PLACE), at=T0)
    assert s.reread("p1", parse(PAGE)) is inc and "example" in inc.location.lower() and inc.geo["confirmed"]


# -- C: the same page id again, its monitor incident gone --------------------------------------------------------------


@pytest.mark.parametrize("ended", [False, True])
def test_the_same_page_id_again_after_its_monitor_incident_is_gone_makes_no_second_card(tmp_path, ended):
    rig = Rig(tmp_path)
    card = rig.page("p1")
    if ended:
        rig.cad.accept(card["id"], {"operator": "Lt. Test"})
        with rig.cad.store.tx() as db:
            db.execute("UPDATE incidents SET status = 'closed', closed_at = ? WHERE id = ?", (T0 + 300, card["id"]))
    snap = snapshot(rig, card["id"])
    got = late_page(rig, "p1", PAGE, T0, now=T0 + 7200)              # a failover: the monitor's state is lost
    assert got["id"] == card["id"] and len(rig.incidents()) == 1
    assert snapshot(rig, card["id"]) == snap
    assert late_page(rig, "p1", PAGE, T0, now=T0 + 7300)["id"] == card["id"] and len(rig.incidents()) == 1


def test_a_different_page_id_is_still_its_own_card(tmp_path):
    rig = Rig(tmp_path)
    card = rig.page("p1")
    got = late_page(rig, "p2", PAGE, T0, now=T0 + 7200)
    assert got["id"] != card["id"] and len(rig.incidents()) == 2


# -- the app: a page re-run says another place ----------------------------------------------------------------------


def test_a_re_run_of_a_page_goes_through_the_match_in_the_app(tmp_path):
    import time
    from dataclasses import replace

    from sizeup.app import App
    from sizeup.sources import FeedEvent
    from tests.test_app import FakeWhisper, cfg, wait
    from tests.test_page_replay import page_audio, queued, send_page

    c = replace(cfg(tmp_path), cad_db=str(tmp_path / "cad.sqlite"))
    app = App(c)
    app.store.geocode = placed
    app._kind = {"South 2": "paging"}
    app.stt.client = FakeWhisper({6: OTHER_PLACE.replace("Engine 60, Ladder 31, ", "")})
    app.stt.start()
    now = time.time()
    pid = send_page(app, page_audio((349.1, 311.1), (741.3, 623.7)), at=now)
    assert wait(lambda: queued(app))
    [card] = queued(app)
    ev = FeedEvent("county", "A1", "ALARM/COMM", "12 EXAMPLE AVE", ("E60",), {"dispatched": now}, {}, ()).as_dict()
    app.cad.sources.apply("source_event", {"event": ev, "label": "County feed", "rank": 1, "seen_at": now})
    assert len(app.cad.state()["incidents"]) == 2
    app._retext(pid, "Port Chester Fire Department, respond to an activated fire alarm. 12 Example Avenue, Time out 1432.",
                "done", 0.9, "m.bin")
    shown = {i["id"]: i["status"] for i in app.cad.state()["incidents"]}
    assert shown[card["id"]] == "dismissed" and sorted(shown.values()).count("dismissed") == 1


def test_a_re_read_with_nothing_better_keeps_the_first_reading():
    s = IncidentStore({"Port Chester FD"}, geocode=lambda d: None)             # no map reading either time
    inc = s.on_page("p1", ["Port Chester FD"], parse(PAGE), at=T0)
    assert s.reread("p1", parse(OTHER_PLACE)) is None and "example" in inc.location.lower()


def test_a_card_a_person_dismissed_is_not_the_page_s_incident(tmp_path):
    rig = Rig(tmp_path)
    card = rig.page("p1")
    rig.cad.store.dismiss(card["id"], operator="Lt. Test", reason="wrong place")
    got = late_page(rig, "p1", PAGE, T0, now=T0 + 7200)
    assert got["id"] != card["id"] and got["status"] == "queued"


def test_a_feed_card_a_person_dismissed_or_closed_early_never_takes_a_page(tmp_path):
    rig = Rig(tmp_path)
    rig.feed.put("A1", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("E60", "L31"), times={"dispatched": T0})
    rig.poll()
    [a] = rig.incidents()
    rig.at(30)
    rig.cad.store.dismiss(a["id"], operator="Lt. Test", reason="duplicate")
    rig.feed.change("A1", closed=True, times={"in_service": T0 + 600})
    rig.at(700)
    rig.poll()
    got = late_page(rig, "p1", PAGE, T0 + 100, now=T0 + 3600)
    assert got["id"] != a["id"] and got["status"] == "queued"
