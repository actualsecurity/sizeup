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
from tests.test_full_department import R, two_towns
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


# -- the county's close (automode "close"): what may and may not happen after each thing the county says ----------------

SCENARIOS = ("one", "one", "two", "two", "notice", "hydrant", "late", "pcfd-dispatched", "pcfd-card", "pcfd-merged",
             "queued", "queued")
EXTRA = ("E62", "E64", "E61")


class County:
    """One call, its county event (two for two towns), and what the rules say the county's close may do to it, kept
    here from what was sent and done, never read back from the code under test."""

    def __init__(self, tmp_path, seed):
        self.r, self.rig, self.log, self.t = random.Random(seed), R(tmp_path), [], 0
        self.kind = self.r.choice(SCENARIOS)
        self.pcfd_begun = self.kind.startswith("pcfd")
        self.had = None            # the latest county time a close of the whole call has had its turn
        self.person_at = None      # a person reopened it
        self.held_said = set()     # the closes a held notice has been told of
        self.at_close: set = set() # what was on it when the county closed it
        self.county_reopened = 0
        self.closed_t = 0          # when it was closed, and who did something else since
        self.busy: set = set()
        self.hydrants = 0
        self.ids = ("C1", "C2") if self.kind == "two" else ("A1",)
        self.state = dict.fromkeys(self.ids, ("open", None))
        self.n = 0
        self.seen = {"closed": 0, "kept": 0, "gone": 0, "reopened": 0, "left": 0, "gone_off": 0}
        self.iid = self.begin()

    def begin(self) -> int:
        rig, kind = self.rig, self.kind
        rig.cad.notif.held = lambda iid: self.hydrants
        if kind == "queued":                                 # a county card nobody accepted (a type nobody maps)
            came = self.r.choice(["pcfd", "pcfd", "60control"])
            rig.mode(came)
            rig.county(units=(), kind="NOBODYS")
            self.pcfd_begun, self.kept, self.closed_at, self.accepted = came == "pcfd", False, None, False
            return rig.iid()
        if kind == "two":
            iid = two_towns(rig, ("R40",), ("E60",))
            self.t = round(rig.clock.t - T0)
        elif kind == "notice":
            rig.county(units=("E60",), kind="NOTIF")
            iid = rig.iid()
        elif kind == "late":
            self.t = 5000
            rig.at(self.t)
            rig.county(units=("R40",), times={"dispatched": T0})
            iid = rig.iid()
        elif kind == "pcfd-dispatched":
            rig.mode("pcfd")
            self.t = 100
            rig.at(self.t)
            rig.mode("60control")
            rig.county(units=("R40",), times={"dispatched": T0 + 50})
            iid = rig.iid()
        elif kind == "pcfd-card":
            rig.mode("pcfd")
            rig.paged()
            self.t = 40
            rig.at(self.t)
            rig.mode("60control")
            rig.county(units=("R40",))
            iid = rig.iid()
        elif kind == "pcfd-merged":
            rig.county(units=("E60", "R40"))
            iid = rig.iid()
            self.t = 100
            rig.at(self.t)
            rig.mode("pcfd")
            rig.paged(pid="p9", text="Port Chester Fire Department, respond to a fire alarm, 7 Made Up Lane.")
            [card] = [i["id"] for i in rig.incidents() if i["id"] != iid]
            rig.cad.sources.merge_page(card, iid, "Lt. Test")
            self.t = 101                                  # (not the same instant as the switch to PCFD)
            rig.at(self.t)
            rig.mode("60control")
        else:
            rig.county(units=("R40", "E60"))
            iid = rig.iid()
        if status(rig, iid) == "queued":
            rig.cad.accept(iid, {"type": "STRU", **WHO})
        return iid

    # -- what is sent --

    def now(self) -> tuple:
        return status(self.rig, self.iid), on_it(self.rig, self.iid)

    def send(self, eids, how, t=None):
        """The county's next list: how each of eids reads now ("closed" at t, "gone" off the list, "open", "same")."""
        for eid in eids:
            ev = self.rig.feed.events[eid]
            if how != "same":
                self.state[eid] = (how, t)
            is_, when = self.state[eid]
            ev.times.pop("in_service", None)
            times = dict(ev.times, **({"in_service": T0 + when} if is_ == "closed" else {}))
            self.n += 1
            self.rig.change_(eid, closed=is_ != "open", times=times, extra={"gone": True} if is_ == "gone" else {},
                             comments=((T0 + self.t, f"note {self.n}"),))

    def report(self, eids, how, t=None):
        before, sixty = self.now(), self.rig.cad.auto.mode() == "60control"
        # two towns: a run already over and given another time is no new close of the call
        turned = self.kind != "two" or (how == "closed" and any(self.state[e][0] != "closed" for e in eids))
        self.send(eids, how, t)
        after, states = self.now(), [self.state[e] for e in self.ids]
        ended = all(s == "closed" for s, _ in states)
        when = max(w for _, w in states) if ended else None
        notice = self.kind == "notice" and (self.rig.cad.store.incident(self.iid)["until_at"] or 0) > self.rig.clock.t
        held = notice or bool(self.hydrants)
        new = ended and turned and (self.had is None or when > self.had)
        close = (new and sixty and not held and not self.pcfd_begun and self.kind != "late" and before[0] != "closed"
                 and (self.person_at is None or when > self.person_at))
        note = (self.log, self.kind, before, after)
        if before[0] == "closed" and after[0] != "closed":           # the county shows it open: once, all of it back
            assert any(s == "open" for s, _ in states) and sixty and self.person_at is None and not self.pcfd_begun, note
            if self.t - self.closed_t > 1800:                    # open again only long after: without its units
                assert not self.at_close & set(after[1]), note
            else:
                assert self.at_close - self.busy <= set(after[1]) and not self.busy & set(after[1]), note
            self.county_reopened += 1
            assert self.county_reopened == 1, note
            self.had = None
            self.seen["reopened"] += 1
        elif close:
            assert after[0] == "closed" and after[1] == [], note
            self.at_close, self.closed_t, self.busy = set(before[1]), self.t, set()
            self.seen["closed"] += 1
        else:
            assert (after[0] == "closed") == (before[0] == "closed"), note
            if not turned:          # (another time on a run already over: its own single rig's time may move it)
                before = after
            released_by_hold = held and sixty and ended and before[0] != "closed"
            one_of_two = self.kind == "two" and not ended        # a run in service releases what it alone lists
            if how == "gone" or self.pcfd_begun or not sixty or (ended and not new and not held):
                assert after == before, note
                self.seen["gone" if how == "gone" else "kept"] += 1
            elif released_by_hold and notice and when not in self.held_said:
                assert after[1] == [], note                     # a notice held until its time: its units still come off
            elif not one_of_two and not released_by_hold:
                assert set(before[1]) <= set(after[1]), note
        if ended and not (sixty and held):
            self.had = when if self.had is None else max(self.had, when)
        if notice and sixty and ended:
            self.held_said.add(when)
        assert not self.pcfd_begun or not self.rig.cad.store.q(
            "SELECT 1 FROM auto_steps WHERE incident_id = ? AND kind IN ('close', 'close?')", (self.iid,)), note

    def lost(self):
        """A close the hub stored and died before applying, then maybe a spell of PCFD dispatching, and a restart."""
        rig, auto = self.rig, self.rig.cad.auto
        if self.kind != "one" or auto.mode() != "60control" or self.now()[0] == "closed" or self.state["A1"][0] != "open":
            return
        real, auto.on_feed = auto.on_feed, lambda iid: None
        when = self.t - 1
        self.send(("A1",), "closed", when)
        auto.on_feed = real
        spell = self.r.random() < 0.5
        if spell:
            rig.mode("pcfd")
            self.t += 10
            rig.at(self.t)
            rig.mode("60control")
        before = self.now()
        restart(rig)
        for _ in range(8):
            self.t += 10
            rig.at(self.t)
            rig.poll()
            rig.tick()
        close = not spell and (self.had is None or when > self.had) and (self.person_at is None or when > self.person_at)
        if close:
            assert self.now() == ("closed", []), (self.log, before, self.now())
            self.at_close, self.closed_t, self.busy = set(before[1]), self.t, set()
        else:
            assert self.now()[0] != "closed" and set(before[1]) <= set(self.now()[1]), (self.log, spell, before, self.now())
        self.had = when if self.had is None else max(self.had, when)

    # -- a queued card --

    def card_report(self, how, t):
        sixty = self.rig.cad.auto.mode() == "60control"
        self.send(("A1",), how, t)
        is_, when = self.state["A1"]
        note = (self.log, self.pcfd_begun, self.kept, self.accepted)
        if is_ != "open" and not self.accepted:
            self.kept = self.kept or self.pcfd_begun or not sixty
        if is_ == "open":
            self.closed_at = None
        elif is_ == "closed" and self.kept and not self.accepted and self.closed_at is None:
            self.closed_at = when
        if self.accepted:                                    # a normal call, a person's: nothing automatic on it
            assert self.now() == ("pending", []), note
        elif is_ != "open" and not self.kept:
            assert status(self.rig, self.iid) == "dismissed", note
            self.seen["gone_off"] += 1
        else:
            assert status(self.rig, self.iid) == "queued", note
            said = next(i for i in self.rig.cad.state()["incidents"] if i["id"] == self.iid).get("county_closed")
            assert said == (None if self.closed_at is None else T0 + self.closed_at), (said, self.closed_at, note)
            self.seen["left"] += 1

    def card_step(self):
        r, rig = self.r, self.rig
        what = r.choices(["close", "gone", "open", "same", "mode", "accept", "restart", "wait"], [5, 2, 3, 3, 3, 1, 1, 2])[0]
        self.log.append((self.t, what))
        if status(rig, self.iid) == "dismissed":
            return
        if what in ("close", "gone", "open", "same"):
            self.card_report(what if what != "close" else "closed", self.t - 1 if what == "close" else None)
        elif what == "mode":
            rig.mode("pcfd" if rig.cad.auto.mode() == "60control" else "60control")
        elif what == "accept" and self.kept and not self.accepted:
            rig.cad.accept(self.iid, {"type": "STRU", **WHO})
            self.accepted = True
            assert self.now() == ("pending", []), self.log
        elif what in ("restart", "wait"):
            before = self.now()
            if what == "restart":
                restart(rig)
            self.t += 1200 if what == "wait" else 0
            rig.at(self.t)
            rig.poll()
            rig.tick()
            rig.cad.expire_until()
            assert self.now() == before, (self.log, before)

    # -- one thing happens --

    def step(self):
        r, rig = self.r, self.rig
        self.t += r.choice([3, 10, 45])
        rig.at(self.t)
        if self.kind == "queued":
            return self.card_step()
        shut = self.now()[0] == "closed"
        what = r.choices(["close", "gone", "open", "same", "mode", "reopen", "put", "restart", "hydrant", "until", "lost",
                          "long", "busy"],
                         [6, 2, 3, 4, 2, 3, 2, 1, 2 if self.kind == "hydrant" else 0, 2 if self.kind == "notice" else 0,
                          2 if self.kind == "one" else 0, 1 if shut and self.kind != "notice" else 0, 2 if shut else 0])[0]
        eids = self.ids if len(self.ids) == 1 or r.random() < 0.2 else (r.choice(self.ids),)
        self.log.append((self.t, what, *eids))
        if what in ("close", "gone", "open", "same"):
            t = self.t - r.choice([1, 1, 20, 90]) if what == "close" else None
            for eid in eids:                                        # a list at a time, each looked at
                self.report((eid,), "closed" if what == "close" else what, t)
        elif what == "mode":
            rig.mode("pcfd" if rig.cad.auto.mode() == "60control" else "60control")
        elif what == "reopen" and self.now()[0] == "closed":
            rig.cad.reopen(self.iid, WHO)
            self.person_at = self.t
        elif what == "put" and self.now()[0] != "closed":
            try:
                rig.put_on(self.iid, r.choice(EXTRA))
            except Exception as e:  # noqa: BLE001 - on it already: nothing done
                self.log.append(str(e))
        elif what == "restart":
            before = self.now()
            restart(rig)
            rig.poll()
            rig.tick()
            assert self.now() == before, (self.log, before)
        elif what == "hydrant":
            self.hydrants = r.choice([0, 1, 3])
        elif what == "lost":
            self.lost()
        elif what == "long":
            self.t += 1900
            rig.at(self.t)
        elif what == "busy" and self.at_close:                      # a unit of the closed call does something else
            name = r.choice(sorted(self.at_close))
            try:
                rig.person(name, "OS")
                rig.person(name, "AV")
                self.busy.add(name)
            except Exception as e:  # noqa: BLE001 - refused: nothing done
                self.log.append(str(e))
        elif what == "until" and self.now()[0] != "closed":
            rig.cad.update(self.iid, {"until_at": r.choice([None, T0 + 40_000]), **WHO})


def county_run(tmp_path, seed) -> County:
    run = County(tmp_path, seed)
    if run.kind == "notice":
        run.rig.cad.update(run.iid, {"until_at": T0 + 40_000, **WHO})
    if run.kind == "hydrant":
        run.hydrants = 2
    for _ in range(25):
        run.step()
    return run


@pytest.mark.parametrize("seed", range(120))
def test_the_countys_close_is_the_last_word_only_under_60_control(tmp_path, seed):
    county_run(tmp_path, 4000 + seed)


def test_the_random_orders_reach_every_scenario_and_outcome(tmp_path):
    kinds, seen = set(), {}
    for seed in range(60):
        (tmp_path / str(seed)).mkdir()
        run = county_run(tmp_path / str(seed), 4000 + seed)
        kinds.add(run.kind)
        for k, n in run.seen.items():
            seen[k] = seen.get(k, 0) + n
    assert kinds == set(SCENARIOS) and all(seen[k] >= (3 if k in ("reopened", "gone_off") else 15) for k in seen), (kinds, seen)


@pytest.mark.parametrize("seed", [77103, 77134])
def test_orders_that_once_left_a_reopened_notice_open_for_good(tmp_path, seed):
    county_run(tmp_path, seed)
