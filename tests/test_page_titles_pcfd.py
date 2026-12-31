"""#1665: with PCFD dispatching the alerts read as they did before pages joined calls by their place. Synthetic only."""

from __future__ import annotations

import pytest

from sizeup.cad import sources as src
from sizeup.push import sources as push
from tests.test_incident_sources import Rig
from tests.test_page_upgrade import FIRST, MAP
from tests.test_street_only import feed_event


@pytest.fixture(autouse=True)
def streets():
    old, unindexed = src.STREETS, src._UNINDEXED
    src.set_streets(MAP)
    yield
    src.STREETS, src._UNINDEXED = old, unindexed


class Whole(Rig):
    def sink(self, kind, d):
        self.sent.append((kind, d))
        self.cad.source_event(d) if kind == "source_event" else self.cad.sources.apply(kind, d)


AT = "Port Chester Fire Department, Ladder 31, 47 Sampleford Avenue, {}. Time out 1500."
UP = "Port Chester Fire Department, upgrade of your last alarm, {}. Time out 1500."
PAGES = {
    "explosion": AT.format("there has been an explosion"),
    "not breathing": AT.format("person not breathing"),
    "trapped": AT.format("a person trapped in an elevator"),
    "fire": AT.format("structure fire"),
    "gas": AT.format("gas leak"),
    "same type": AT.format("commercial alarm"),
    "unreadable": AT.format("blorp situation"),
    "up explosion": UP.format("there has been an explosion"),
    "up not breathing": UP.format("person not breathing"),
    "up trapped": UP.format("a person trapped"),
    "up fire": UP.format("to a structure fire"),
    "up alone": UP.format("full department response"),
}


def titles(tmp_path, text, at) -> list[str]:
    rig = Whole(tmp_path)
    rig.cad.auto.set_mode("pcfd", "test")
    feed_event(rig, "A1", "47 SAMPLEFORD AVE", ("E60",), typ="ALARM/COMM")
    rig.at(30)
    rig.page("p1", FIRST)
    rig.at(at)
    rig.poll()
    rig.page("p2", text, fresh=True)
    got = [x for x in push.dispatches(rig.cad, rig.clock.t, 0.0) if not x.merged_into]
    return [x.title for x in sorted(got, key=lambda x: int(x.incident))]


WANT = {                                            # what main gives
    ('explosion', 60): ['Alarm · Commercial', 'New call'],
    ('explosion', 1800): ['Alarm · Commercial', 'New call'],
    ('not breathing', 60): ['Alarm · Commercial', 'New call'],
    ('not breathing', 1800): ['Alarm · Commercial', 'New call'],
    ('trapped', 60): ['Alarm · Commercial', 'New call'],
    ('trapped', 1800): ['Alarm · Commercial', 'New call'],
    ('fire', 60): ['Alarm · Commercial', 'Structure fire'],
    ('fire', 1800): ['Alarm · Commercial', 'Structure fire'],
    ('gas', 60): ['Alarm · Commercial', 'Hazard · Gas'],
    ('gas', 1800): ['Alarm · Commercial', 'Hazard · Gas'],
    ('same type', 60): ['Alarm · Commercial'],
    ('same type', 1800): ['Alarm · Commercial', 'Alarm · Commercial'],
    ('unreadable', 60): ['Alarm · Commercial'],
    ('unreadable', 1800): ['Alarm · Commercial', 'New call'],
    ('up explosion', 60): ['Upgrade, explosion'],
    ('up explosion', 1800): ['Upgrade, explosion'],
    ('up not breathing', 60): ['Upgrade, not breathing'],
    ('up not breathing', 1800): ['Upgrade, not breathing'],
    ('up trapped', 60): ['Upgrade'],
    ('up trapped', 1800): ['Upgrade'],
    ('up fire', 60): ['Upgrade, structure fire'],
    ('up fire', 1800): ['Upgrade, structure fire'],
    ('up alone', 60): ['Upgrade: full department response'],
    ('up alone', 1800): ['Upgrade: full department response'],
}


@pytest.mark.parametrize("at", [60, 1800])
@pytest.mark.parametrize("name", PAGES)
def test_pcfd_titles_as_before(tmp_path, name, at):
    assert titles(tmp_path, PAGES[name], at) == WANT[name, at]
