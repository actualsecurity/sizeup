"""The automatic release and close under random orders (#1385, fixed seeds): full sets, placeholders, lists that flap, a
feed that fails, misheard and half-heard words, a person, a restart. Checked at every timed close and at the end; invented
data only."""

from __future__ import annotations

import json
import random

import pytest

from sizeup.cad.autorelease import OP, TIMED
from tests.test_auto_release import MA, SENT_BACK, WHO, control, says, status, wait
from tests.test_early_accept import restart
from tests.test_full_department import R
from tests.test_incident_sources import T0
from tests.test_opchannel import ROWS

pytestmark = pytest.mark.hand_dispatch_gate
SPOKEN = {"R40": "Rescue 40", "E60": "Engine 60", "TL2": "Tower Ladder 2", "2393": "2393", "L31": "Ladder 31"}
WORDS = ["{} returning", "{} in service", "{} available", "{} back in service, 1412", "{} returning to quarters",
         "{} returning for more hose", "{} in service at the hydrant", "{} in service shortly", "{} will be in service",
         "{} returning to the scene", "{} responding", "{} on location", "{} in surface", "{} returning. With the saw.",
         "{} is fine", "{} stand by", "Copy, {}", "{} returning 10-4", "{} in service, stretching a line",
         "{} available in the area", "{} returning now with the extinguisher", "{} returning, no water used",
         "{} returning, sprinkler head", "{} available for another call", "{} in service, investigating", "{} returning, standing by"]
TOLD = ["{}, you can go back in service.", "{}, you can go back in service when you're clear.", SENT_BACK,
        "All mutual aid companies are in service.", "{} respond to 412 Sample Road", "{}, are you in service?"]


class Run:
    def __init__(self, tmp_path, seed):
        self.r, self.rig, self.log, self.t, self.n = random.Random(seed), R(tmp_path), [], 0.0, 0
        self.closed, self.wrong = [], []
        self.county = {"closed": 0, "pcfd": 0}
        self.rig.cad.source_rows = lambda: ROWS
        self.guard()

    def guard(self):
        """What must hold at a timed close, looked at in the store just before it. Kept in self.wrong: raised here, the
        sweep's own try would swallow it."""
        auto, real = self.rig.cad.auto, self.rig.cad.auto._do_close

        def close(iid, t, op, label, released=(), source="county", text=""):
            if source == TIMED:
                q = self.rig.cad.store.q
                on = q("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? AND "
                       "a.cleared_at IS NULL", (iid,))
                if on:
                    self.wrong.append(("closed under", [x["name"] for x in on]))
                for x in q("SELECT data FROM source_reports WHERE incident_id = ? AND source = 'county' AND merged_into = '' "
                           "AND gone_at IS NULL", (iid,)):
                    d = json.loads(x["data"])
                    if d.get("closed") or (d.get("times") or {}).get("in_service"):
                        continue
                    listed = [n for n in d.get("units") or [] if n in SPOKEN
                              and not ((d.get("unit_times") or {}).get(n) or {}).get("in_service")]
                    if listed:
                        self.wrong.append(("closed while listed", listed))
                self.closed.append(iid)
            return real(iid, t, op, label, released, source, text)
        auto._do_close = close
        end, listed = auto._end_call, auto._release_listed

        def county_may(what, iid):                  # the county's close: 60 Control only, and only a real one
            if auto.mode() != "60control":
                self.wrong.append((what, "in PCFD mode"))
            d = auto._best(iid)[0] or {}
            if not auto._ended(d):
                self.wrong.append((what, "the county never closed it", d.get("closed"), d.get("times")))

        def end_call(iid, t, op, source, text, released=(), why=""):
            if why:                                  # (the county's close itself; a question's or a timer's has none)
                county_may("closed", iid)
            return end(iid, t, op, source, text, released, why)

        def release_listed(iid, t, op, label, names):
            county_may("released", iid)
            return listed(iid, t, op, label, names)
        auto._end_call, auto._release_listed = end_call, release_listed

    def to(self, dt):
        self.t += dt
        self.rig.at(self.t)

    def step(self, iid):
        r, rig = self.r, self.rig
        ev = rig.feed.events.get("A1")
        what = r.choices(["say", "tell", "list", "flap", "time", "comment", "wait", "long", "person", "page", "restart",
                          "outage", "mode", "over"], [9, 4, 5, 4, 3, 1, 6, 5, 3, 1, 1, 1, .5, .3])[0]
        self.log.append((round(self.t), what))
        self.n += 1
        name = r.choice(list(SPOKEN))
        if what == "say":
            who = r.choice([name, name, name, "", r.choice(list(SPOKEN))])
            text = r.choice(WORDS).format(SPOKEN[name])
            self.log.append((who, text))
            says(rig, f"307-{self.n}-call_{self.n}-t0", self.t, text, rig_=who)
        elif what == "tell":
            control(rig, f"307-{self.n}-call_{self.n}-t0", self.t, r.choice(TOLD).format(SPOKEN[name]))
        elif what in ("list", "flap") and ev is not None:
            was = rig.feed.events["A1"].units
            some = r.choice([(), ("DPT239",), ("E9901",), ("E9901",), ("E9901",), tuple(r.sample(list(SPOKEN), 2)),
                             (*was, name), tuple(u for u in was if u != name)])
            self.log.append(some)
            rig.change_(units=tuple(dict.fromkeys(some)))
            if what == "flap":
                self.to(5)
                rig.change_(units=was)
        elif what == "time" and ev is not None:
            times = {**rig.feed.events["A1"].unit_times}
            for n in r.sample(list(SPOKEN), r.choice([1, 2, 5])):
                times[n] = {**times.get(n, {}), r.choice(["in_service", "in_service", "on_location"]): T0 + self.t - 5}
            if r.random() < 0.3:                                             # sent again
                times[name] = {"dispatched": T0 + self.t - 3}
            rig.change_(unit_times=times)
        elif what == "comment" and ev is not None:
            rig.change_(comments=(*rig.feed.events["A1"].comments, (T0 + self.t - 2, r.choice([MA, "MA CO'S IN SERVICE"]))))
        elif what == "wait":
            wait(rig, r.choice([10, 40, 130]))
            self.t = rig.clock.t - T0
        elif what == "long":
            wait(rig, 700)
            self.t = rig.clock.t - T0
        elif what == "person":
            try:
                rig.cad.unit_status(rig.uid(name), {"status": r.choice(["AV", "AV", "OL"]), **WHO})
            except Exception as e:  # noqa: BLE001 - refused: nothing done
                self.log.append(str(e))
        elif what == "page":
            rig.paged(f"p{self.n}")
        elif what == "restart":
            restart(rig)
            self.guard()
        elif what == "outage":
            rig.feed.outage(raise_=True)
            wait(rig, 150)
            rig.feed.recover()
            self.t = rig.clock.t - T0
        elif what == "mode":
            rig.mode("pcfd")
            self.to(20)
            rig.mode("60control")
        elif what == "over" and ev is not None:
            rig.change_(times={"dispatched": T0, "in_service": T0 + self.t - 1})
        self.to(r.choice([1, 7, 31]))
        rig.poll()
        rig.tick()


@pytest.mark.parametrize("seed", range(80))
def test_never_closed_under_a_rig_nor_against_the_county(tmp_path, seed):
    run = Run(tmp_path, seed)
    rig, r = run.rig, run.r
    kind = r.choice(["ALARM/COMM", "ALARM/COMM", "MA/FIRE"])
    rig.county(units=r.choice([("DPT239",), ("DPT239", "R40"), ("R40", "2393", "E9901"), ("R40",), ("E60", "R40", "L31")]), kind=kind)
    if r.random() < 0.7:
        run.to(34)
        rig.paged()
    iid = rig.iid()
    if status(rig, iid) == "queued":
        rig.cad.accept(iid, {"type": "STRU", **WHO})
    for _ in range(30):
        run.step(iid)
        assert not run.wrong, (run.wrong, run.log)
        assert not rig.cad.store.q("SELECT 1 FROM events WHERE operator = ? AND text LIKE '%released'", (OP,)), run.log
        for x in rig.cad.store.q("SELECT incident_id, COUNT(*) AS n FROM auto_steps WHERE kind = 'close-past' GROUP BY 1"):
            assert x["n"] <= 1, run.log
        for x in rig.cad.store.q("SELECT ref, COUNT(*) AS n FROM auto_steps WHERE kind = 'assign' AND ref LIKE 'again:%' GROUP BY "
                                 "incident_id, unit_id, ref"):
            assert x["n"] <= {"again:list": 2, "again:said": 1}.get(x["ref"], 1), run.log     # (a dispatch time: once each)
        for x in rig.cad.store.q("SELECT text, COUNT(*) AS n FROM events WHERE text LIKE 'County lists % again' GROUP BY incident_id, text"):
            assert x["n"] == 1, run.log
        assert len(run.closed) == len(set(run.closed)), run.log               # after a reopening only asked


@pytest.mark.parametrize("seed", range(40))
def test_no_rig_is_left_off_by_the_list_alone_while_the_county_lists_it(tmp_path, seed):
    """However it went: once the list has been steady, a rig only the list freed is on the call again."""
    run = Run(tmp_path, 2000 + seed)
    rig = run.rig
    rig.county(units=("R40", "2393", "E9901"), kind="MA/FIRE")
    iid = rig.iid()
    if status(rig, iid) == "queued":
        rig.cad.accept(iid, {"type": "STRU", **WHO})
    for _ in range(20):
        run.step(iid)
    wait(rig, 700)
    auto, rel = rig.cad.auto, rig.cad.auto.rel
    if auto.mode() != "60control" or status(rig, iid) not in ("pending", "active"):
        return
    for n in SPOKEN:
        u = rig.cad.store.unit(rig.uid(n))
        freed = rel._freed(iid, u["id"], n)
        if freed and freed["kind"] == "list" and not freed["held"] and rel._listed(iid, u["id"]) and u["incident_id"] is None \
                and rig.cad.store.lists.role(u["status"]) != "oos":
            raise AssertionError((n, run.log))


def test_the_random_orders_reach_the_timed_close_and_the_question(tmp_path):
    """The check above means something only when these happen."""
    closes = asks = 0
    for seed in range(40):
        (tmp_path / str(seed)).mkdir()
        run = Run(tmp_path / str(seed), 1000 + seed)
        run.rig.county(units=("R40", "2393", "E9901"), kind="MA/FIRE")
        iid = run.rig.iid()
        if status(run.rig, iid) == "queued":
            run.rig.cad.accept(iid, {"type": "STRU", **WHO})
        for _ in range(25):
            run.step(iid)
        closes += len(run.closed)
        asks += run.rig.cad.store.one("SELECT COUNT(*) AS n FROM auto_steps WHERE kind = 'close?' AND source = ?", (TIMED,))["n"]
    assert closes >= 3 and asks >= 3, (closes, asks)


def on_it(rig, iid):
    return sorted(x["name"] for x in rig.cad.store.q("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                                                     "WHERE a.incident_id = ? AND a.cleared_at IS NULL", (iid,)))


def county_step(run, iid, what):
    """The county's side of the close, and a person's and the mode's around it. After a real close applied in 60
    Control mode nothing is on the call and it is closed; in PCFD mode it changes nothing."""
    rig, auto = run.rig, run.rig.cad.auto
    ev = rig.feed.events.get("A1")
    if ev is None:
        return
    run.log.append((round(run.t), what))
    if what == "switch":
        rig.mode("pcfd" if auto.mode() == "60control" else "60control")
    elif what == "reopen":
        try:
            rig.cad.reopen(iid, WHO)
        except Exception as e:  # noqa: BLE001 - not closed
            run.log.append(str(e))
    elif what == "opens":
        ev.times.pop("in_service", None)
        rig.change_(closed=False, extra={})
    elif what == "gone":
        before = (status(rig, iid), on_it(rig, iid))
        if not ev.closed and "in_service" not in ev.times:
            rig.change_(closed=True, extra={"gone": True})
            after = (status(rig, iid), on_it(rig, iid))
            assert after[0] == before[0] or after[0] != "closed", run.log
    elif what == "close":
        run.to(2)                                       # a time of its own
        ev.times.pop("in_service", None)
        rig.change_(closed=False, extra={})             # open, so what follows is a new close
        before = (status(rig, iid), on_it(rig, iid))
        run.to(3)
        t = T0 + run.t - 1
        row = auto._tracking(iid)
        marked = auto._marked_at(iid, "close")
        new = before[0] in ("pending", "active") and (row["ended"] is None or t > row["ended"]) \
            and (marked is None or t > marked)
        sixty = auto.mode() == "60control"
        rig.change_(closed=True, times={"in_service": t})
        run.county["closed" if sixty and new else "pcfd"] += not sixty or new
        if not sixty:
            assert (status(rig, iid), on_it(rig, iid)) == before, run.log
        elif new:
            assert status(rig, iid) == "closed" and on_it(rig, iid) == [], (on_it(rig, iid), run.log)
    assert not run.wrong, (run.wrong, run.log)


def county_run(tmp_path, seed):
    run = Run(tmp_path, seed)
    rig, r = run.rig, run.r
    rig.county(units=r.choice([("DPT239",), ("DPT239", "R40"), ("R40", "2393", "E9901"), ("E60", "R40", "L31")]),
               kind=r.choice(["ALARM/COMM", "MA/FIRE"]))
    if r.random() < 0.7:
        run.to(34)
        rig.paged()
    iid = rig.iid()
    if status(rig, iid) == "queued":
        rig.cad.accept(iid, {"type": "STRU", **WHO})
    for _ in range(30):
        if r.random() < 0.3:
            county_step(run, iid, r.choice(["close", "close", "switch", "reopen", "opens", "gone"]))
        else:
            run.step(iid)
        assert not run.wrong, (run.wrong, run.log)
    return run


@pytest.mark.parametrize("seed", range(80))
def test_the_countys_close_is_the_last_word_only_under_60_control(tmp_path, seed):
    county_run(tmp_path, 4000 + seed)


def test_the_random_orders_reach_both_modes_closes(tmp_path):
    reached = {"closed": 0, "pcfd": 0}
    for seed in range(20):
        (tmp_path / str(seed)).mkdir()
        for k, n in county_run(tmp_path / str(seed), 4000 + seed).county.items():
            reached[k] += n
    assert reached["closed"] >= 10 and reached["pcfd"] >= 10, reached
