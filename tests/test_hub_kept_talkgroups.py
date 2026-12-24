"""#1248: the hub keeps the station's talkgroup rows across a restart, and a talkgroup turned off since then stays off.
Everything is invented."""
from __future__ import annotations

import json

import pytest

from sizeup import sourcekeys
from sizeup.cloud.hub import HubApp
from tests.test_cloud import hub_cfg

COUNTY = sourcekeys.COUNTY


def tg(n, group="Example Fire", system=COUNTY, **kw):
    return {"tg": n, "system": system, "source": f"p25:{system}:{n}", "name": f"Example Talkgroup {n}", "group": group,
            "record": True, "encrypted": False, "tier": None, "main": False, "ours": False, "count": 3, "last": 1e9, **kw}


ROWS = [tg(65001), tg(65002), tg(65003, "Example Works"), tg(65010, "Example PD", "example", tier="record")]


def report(app, rows):
    app.hub._state(json.dumps({"at": 0, "status": {"id": "st", "talkgroups": rows}}).encode())


def start(tmp_path):
    return HubApp(hub_cfg(tmp_path), log=lambda m: None)


def rows_of(app):
    return {r["source"]: r for r in app.cad.source_rows()}


def switched(app, ok=None):
    """The station answers the hub's switches (ok: its answer), and is there."""
    sent = []
    app.hub.remote = lambda fn, *a: sent.append((fn, a)) or ok
    app.hub.connected = lambda: True
    return sent


def test_the_rows_are_there_after_a_restart_until_the_station_reports(tmp_path):
    first = start(tmp_path)
    assert rows_of(first) == {}
    report(first, ROWS)
    again = start(tmp_path)
    got = rows_of(again)
    assert sorted(got) == sorted(r["source"] for r in ROWS) and not again.hub.connected()
    assert got[f"p25:{COUNTY}:65001"]["record"] is True and got["p25:example:65010"]["tier"] == "record"
    assert not {"count", "last", "dropped"} & set(got["p25:example:65010"])
    report(again, [tg(65001, record=False)])                        # its word replaces what was kept
    assert [(r["source"], r["record"]) for r in start(tmp_path).cad.source_rows()] == [(f"p25:{COUNTY}:65001", False)]
    report(start(tmp_path), [])
    assert start(tmp_path).cad.source_rows() == []


@pytest.mark.parametrize("switch,source,tier", [
    (lambda a: a.set_talkgroup(65001, record=False), f"p25:{COUNTY}:65001", None),
    (lambda a: a.set_talkgroup(65001, record=False, system=COUNTY), f"p25:{COUNTY}:65001", None),
    (lambda a: a.set_talkgroup(65010, tier="off", system="example"), "p25:example:65010", "off"),
    (lambda a: a.set_talkgroup(65010, tier="activity", system="example"), "p25:example:65010", "activity"),
    (lambda a: a.set_talkgroup(65010, record=False, system="example"), "p25:example:65010", None),
    (lambda a: a.set_talkgroup(65010, record=False, transcribe=False, alerts=False, system="example"),
     "p25:example:65010", "off"),
    (lambda a: a.set_talkgroup_group("Example Works", record=False), f"p25:{COUNTY}:65003", None),
])
def test_a_talkgroup_turned_off_stays_off_after_a_restart_with_no_new_report(tmp_path, switch, source, tier):
    app = start(tmp_path)
    report(app, ROWS)
    sent = switched(app)
    assert switch(app) is None and len(sent) == 1
    got = rows_of(start(tmp_path))
    assert got[source]["record"] is False and (tier is None or got[source]["tier"] == tier)
    assert [k for k, r in got.items() if not r["record"]] == [source]              # and no other


def test_a_switch_the_station_never_answered_is_still_off_after_a_restart(tmp_path):
    app = start(tmp_path)
    report(app, ROWS)
    switched(app)

    def lost(fn, *a):
        raise RuntimeError("the station did not answer")
    app.hub.remote = lost
    assert app.set_talkgroup(65001, record=False)
    assert rows_of(start(tmp_path))[f"p25:{COUNTY}:65001"]["record"] is False
    report(app, ROWS)                                             # it never ran there: its word is kept again
    assert rows_of(start(tmp_path))[f"p25:{COUNTY}:65001"]["record"] is True


def test_with_the_station_away_a_switch_changes_nothing_kept(tmp_path):
    app = start(tmp_path)
    report(app, ROWS)
    assert "back" in start(tmp_path).set_talkgroup(65001, record=False)
    assert rows_of(start(tmp_path))[f"p25:{COUNTY}:65001"]["record"] is True


def test_a_report_that_changes_only_counts_writes_nothing(tmp_path):
    app = start(tmp_path)
    report(app, ROWS)
    wrote, put = [], app.mdb.put
    app.mdb.put = lambda k, v: wrote.append(k) or put(k, v)
    report(app, [dict(r, count=r["count"] + 1, last=2e9, dropped=1) for r in reversed(ROWS)])
    assert "talkgroups" not in wrote
    report(app, [dict(ROWS[0], record=False), *ROWS[1:]])
    assert wrote.count("talkgroups") == 1


@pytest.mark.parametrize("bad", ["{", '"x"', "[1]", '{"a":1}'])
def test_an_unreadable_copy_is_no_talkgroups(tmp_path, bad):
    app = start(tmp_path)
    app.mdb.put("talkgroups", bad)
    assert start(tmp_path).cad.source_rows() == []
