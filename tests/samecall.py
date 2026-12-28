"""The harness of tests/test_same_call_table.py (#1528): a CAD on a faked clock, two reports of a call put in through
the real entry points, and how they came out. Synthetic only: made-up streets, numbers, places, units and ids.

Entry points: a page heard (the monitor, then Cad.from_monitor), a county event new or changed (the adapter's poll),
an alert level on the radio (AirportWatch.heard_radio) and the station phone ringing (PreAlerts.ring). No private
helper of sizeup/cad/sources.py is called, so the deciding can move without moving this."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sizeup.cad import sources as src
from sizeup.dispatch import parse
from sizeup.incidents import IncidentStore
from tests.test_airport_watch import CHANNELS, normalize
from tests.test_incident_sources import T0
from tests.test_page_duplicates import Dup
from tests.test_prealert import offline, ring_msg

DEPTS = {"pc": "Port Chester FD", "rb": "Rye Brook FD"}
MODES = ("60control", "pcfd")
MINUTE = 60


@dataclass(frozen=True)
class County:
    location: str
    kind: str = "ALARM/COMM"
    units: tuple = ("E62", "E64")
    eid: str = ""                               # its event id ("": A1 for the first report, B1 for the second)
    extra: tuple = ()                           # more of the event, as (name, value) pairs
    ago: float = 0                              # how long before it is first listed the county dispatched it


@dataclass(frozen=True)
class Page:
    text: str
    to: str = "pc"


@dataclass(frozen=True)
class Radio:
    text: str


@dataclass(frozen=True)
class Ring:
    pass


@dataclass(frozen=True)
class Row:
    name: str
    why: str
    a: object                                   # the first report (None: only b, against the calls `before`)
    b: object                                   # the second
    want: str                                   # today's answer, the same on every path not named in `but`
    but: dict = field(default_factory=dict)     # {"<mode> <path>": outcome}: the paths that answer otherwise today
    gap: float = 40                             # seconds from the first report to the second
    close: float | None = None                  # the county closes the first call this long after the first report
    aired: float | None = None                  # the second is a page that aired then, processed at `gap`
    swap: bool = True                           # False: the order is part of the facts
    before: tuple = ()                          # county calls already open: ((eid, County, seconds, <= 0), ...)


class Call(Dup):
    """Dup (the county feed, the page monitor, a street map) with the airport watch and the phone line."""

    def __init__(self, gaz, mode: str):
        super().__init__(None, gaz)                          # (no file: the CAD's database is in memory)
        self.cad.airport_watch.configure(CHANNELS, lambda: [], (2, 3))
        self.cad.prealert = offline(self.cad)
        if mode != "60control":
            self.cad.dispatch_mode({"mode": mode, "operator": "Lt. Test"})
        self.pids = 0

    # -- the entry points: each returns a function telling, at the end, which event that report is on ----------------

    def county_report(self, eid: str, r: County, blank_first: bool = False):
        more = dict(r.extra)
        if r.ago:
            more["times"] = {"dispatched": self.clock.t - r.ago}
        if blank_first:                                      # listed with no address or units yet, filled in 20 s on
            self.county(eid=eid, location="", kind=r.kind, units=(), **more)
            self.clock.t += 20
            self.change_(eid, location=r.location, units=r.units)
        else:
            self.county(eid=eid, location=r.location, kind=r.kind, units=r.units, **more)

        def on():
            row = self.cad.store.one("SELECT incident_id FROM source_reports WHERE source = 'county' AND ref = ?", (eid,))
            return row["incident_id"] if row else None
        return on

    def heard(self, text: str, to: str, at: float | None = None):
        self.pids += 1
        inc = self.monitor.on_page(f"p{self.pids}", [DEPTS[to]], parse(text), at=self.clock.t if at is None else at)
        self.cad.from_monitor(inc)
        return inc.id

    def page_report(self, r: Page, short_first: bool = False, at: float | None = None):
        if short_first:                                      # first read without the address, then all of it
            self.heard(re.sub(r"(respond to [^,]*),.*", r"\1.", r.text), r.to)
            self.clock.t += 20
        mid = self.heard(r.text, r.to, at)
        return lambda: self.cad.sources.paging_incident(str(mid))

    def radio_report(self, r: Radio):
        self.pids += 1
        t = self.clock.t
        a = self.cad.airport_watch.heard_radio({"id": f"r{self.pids}", "channel": "Fire/EMS 15", "talkgroup": 307,
                                                "start": t, "text": normalize(r.text)})
        return lambda: self.cad.airport_alerts.get(a["id"])["incident_id"] if a else None

    def ring_report(self):
        self.pids += 1
        p = self.cad.prealert.ring(ring_msg(f"ring{self.pids}", at=self.clock.t))
        return lambda: self.cad.prealert.get(p["id"])["incident_id"]

    def report(self, eid: str, r, path: str = "", at: float | None = None):
        if isinstance(r, County):
            return self.county_report(eid, r, blank_first=path == "update")
        if isinstance(r, Page):
            return self.page_report(r, short_first=path == "partial", at=at)
        if isinstance(r, Radio):
            return self.radio_report(r)
        return self.ring_report()

    # -- how it came out --------------------------------------------------------------------------------------------

    def relation(self, one: int | None, two: int | None) -> str:
        """What the two reports' events are to each other, as the console shows it."""
        if one is None or two is None:
            return "none"                                    # one of them is on no event
        if one == two:
            return "joined"
        shown = {i["id"]: i for i in self.cad.state()["incidents"]}
        for key, word in (("nested_in", "nested"), ("merge_offer", "offered")):
            for x, y in ((one, two), (two, one)):
                if ((shown.get(x) or {}).get(key) or {}).get("into") == y:
                    return word
        refs = {x: src._ref(self.cad.store.incident(x)) for x in (one, two)}
        ids = {x: f"event {x}" for x in (one, two)}          # (noted before it had a number)
        for x, y in ((one, two), (two, one)):
            for e in self.cad.store.q("SELECT text FROM events WHERE incident_id = ? AND text LIKE 'Possibly the same as %'",
                                      (x,)):
                if any(e["text"].startswith(f"Possibly the same as {w}:") for w in (refs[y], ids[y])):
                    return "noted"                           # a new card, "possibly the same" on both timelines
        return "new"


def paths(row: Row, mode: str = MODES[0]) -> list[str]:
    """Every order and way these two facts can arrive: "ab" first then second, "ba" the other way round, and after a
    colon how: update (the later county event listed blank, then filled), partial (the later page read without its
    address, then whole), repeat (the earlier page heard again after the other report), restart (the later page heard by
    a monitor that never heard the first: a restart, another station). PCFD mode: the two orders only."""
    orders = [("ab", row.a, row.b)] + ([("ba", row.b, row.a)] if row.swap and row.a is not None else [])
    out = []
    for order, first, later in orders:
        out.append(order)
        if mode != MODES[0]:
            continue
        if isinstance(later, County):
            out.append(f"{order}:update")
        if isinstance(later, Page) and row.aired is None:
            out.append(f"{order}:partial")
            if isinstance(first, Page):
                out.append(f"{order}:restart")
        if isinstance(first, Page) and row.aired is None and row.gap < 5 * MINUTE:
            out.append(f"{order}:repeat")
    return out


def afterwards(row: Row, path: str) -> list[str]:
    """For a county event and a page, the two more looks taken on a direct path: changed (the county then adds a unit)
    and closed (then closes the event: joined, or still apart)."""
    both = {type(row.a), type(row.b)} == {County, Page}
    return [f"{path}:changed", f"{path}:closed"] if both and ":" not in path and row.close is None else []


def outcomes(gaz, row: Row, mode: str, path: str) -> dict:
    """{path: how it came out}: the path itself, and afterwards()."""
    order, _, how = path.partition(":")
    first, later = (row.a, row.b) if order == "ab" else (row.b, row.a)
    rig = Call(gaz, mode)
    seen = {}
    for eid, r, at in row.before:
        rig.at(at)
        seen[eid] = rig.county_report(eid, r)
    eids = ["A1", "B1"] if order == "ab" else ["B1", "A1"]
    eids = [getattr(r, "eid", "") or eid for r, eid in zip((first, later), eids)]
    rig.at(0)
    one = rig.report(eids[0], first) if first is not None else None
    if row.close is not None:
        rig.at(row.close)
        rig.change_(eids[0], closed=True, times={"in_service": rig.clock.t})
    rig.at(row.gap)
    if how == "restart":
        rig.monitor = IncidentStore(set(DEPTS.values()), geocode=rig.monitor._geocode)
    two = rig.report(eids[1], later, how, at=None if row.aired is None else T0 + row.aired)
    if how == "repeat":
        rig.clock.t += 30
        rig.heard(first.text, first.to)
    if row.before:                                           # which of the open calls the last report went to
        last = two()
        got = {eid: rig.relation(on(), last) for eid, on in seen.items()}
        return {path: " ".join(f"{w}:{eid}" for eid, w in got.items() if w != "new") or "new"}
    out = {path: rig.relation(one(), two())}
    if afterwards(row, path):
        eid, county = (eids[0], first) if isinstance(first, County) else (eids[1], later)
        rig.clock.t += 30
        rig.change_(eid, units=(*county.units, "TL2"))
        out[f"{path}:changed"] = rig.relation(one(), two())
        rig.clock.t += 60
        rig.change_(eid, closed=True, times={"in_service": rig.clock.t})
        out[f"{path}:closed"] = "joined" if one() == two() else "apart"
    return out
