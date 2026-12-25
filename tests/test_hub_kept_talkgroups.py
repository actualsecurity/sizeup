"""#1248: the hub keeps the station's talkgroup rows across a restart, and a talkgroup turned off since then stays off.
Everything is invented."""
from __future__ import annotations

import json
import threading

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
    assert not {"count", "last", "dropped"} & set(json.loads(again.mdb.get("talkgroups"))[0])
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


@pytest.mark.parametrize("switch,source", [
    (lambda a: a.set_talkgroup(65001, record=False), f"p25:{COUNTY}:65001"),
    (lambda a: a.set_talkgroup(65010, tier="off", system="example"), "p25:example:65010"),
    (lambda a: a.set_talkgroup_group("Example Works", record=False), f"p25:{COUNTY}:65003"),
])
def test_with_the_station_away_off_holds_here_and_says_the_station_has_not_got_it(tmp_path, switch, source):
    report(start(tmp_path), ROWS)
    app = start(tmp_path)
    assert "switches work when it's back" in switch(app)
    for got in (rows_of(app), rows_of(start(tmp_path))):
        assert got[source]["record"] is False and sum(not r["record"] for r in got.values()) == 1
    report(app, ROWS)                                               # it never had it: its word again
    assert rows_of(app)[source]["record"] is True and rows_of(start(tmp_path))[source]["record"] is True


def test_with_the_station_away_on_changes_nothing_until_it_reports(tmp_path):
    report(start(tmp_path), [tg(65001, record=False), tg(65010, system="example", record=False, tier="off")])
    app = start(tmp_path)
    assert app.set_talkgroup(65001, record=True) and app.set_talkgroup(65010, tier="record", system="example")
    for got in (rows_of(app), rows_of(start(tmp_path))):
        assert [r["record"] for r in got.values()] == [False, False] and got["p25:example:65010"]["tier"] == "off"


@pytest.mark.parametrize("switch", [lambda a: a.set_talkgroup(65001, record=False),
                                    lambda a: a.set_talkgroup_group("Example Fire", record=False)])
def test_a_report_taken_while_the_station_answers_does_not_turn_it_back_on(tmp_path, switch):
    app = start(tmp_path)
    report(app, ROWS)
    switched(app)
    app.hub.remote = lambda fn, *a: report(app, ROWS)                # (built before the station ran the switch)
    assert switch(app) is None
    for got in (rows_of(app), rows_of(start(tmp_path))):
        assert got[f"p25:{COUNTY}:65001"]["record"] is False


def test_a_switch_after_a_restart_keeps_every_other_row(tmp_path):
    report(start(tmp_path), ROWS)
    app = start(tmp_path)
    switched(app)
    assert app.set_talkgroup(65001, record=False) is None
    assert sorted(rows_of(start(tmp_path))) == sorted(r["source"] for r in ROWS)
    again = start(tmp_path)
    wrote, put = [], again.mdb.put
    again.mdb.put = lambda k, v: wrote.append(k) or put(k, v)
    report(again, [dict(ROWS[0], record=False), *ROWS[1:]])          # the same rows as saved: nothing written
    assert "talkgroups" not in wrote


class Slow:
    """The first write of the rows waits until `go`: whatever else changes them meanwhile must wait for the lock."""

    def __init__(self, app):
        self.writing, self.go, self.first, put = threading.Event(), threading.Event(), True, app.mdb.put

        def slow(k, v):
            if k == "talkgroups" and self.first:
                self.first = False
                self.writing.set()
                self.go.wait(5)
            put(k, v)
        app.mdb.put = slow


@pytest.mark.parametrize("first", ["a switch", "a report"])
def test_two_changes_at_once_lose_neither(tmp_path, first):
    app = start(tmp_path)
    report(app, ROWS)
    slow = Slow(app)
    off = lambda n: app.hub.keep_off(lambda r: r.get("tg") == n, None)          # noqa: E731
    changed = [dict(ROWS[0], name="Renamed"), *ROWS[1:]]
    one = threading.Thread(target=(lambda: off(65001)) if first == "a switch" else (lambda: report(app, changed)))
    two = threading.Thread(target=lambda: off(65002))
    one.start()
    assert slow.writing.wait(5)
    two.start()
    two.join(0.3)
    assert two.is_alive()                                           # it waits: the first is still being written
    slow.go.set()
    one.join(5)
    two.join(5)
    for got in (rows_of(app), rows_of(start(tmp_path))):
        assert got[f"p25:{COUNTY}:65002"]["record"] is False
        if first == "a switch":
            assert got[f"p25:{COUNTY}:65001"]["record"] is False
        else:
            assert got[f"p25:{COUNTY}:65001"]["name"] == "Renamed"


def test_a_marked_re_tag_waits_for_a_real_report(tmp_path):
    report(start(tmp_path), [tg(65001, service_auto="fire", service="fire")])
    app = start(tmp_path)
    key = f"p25:{COUNTY}:65001"
    app.cad.store.db.execute("INSERT INTO radio_retag_pending (key, at, operator) VALUES (?, ?, ?)", (key, 1.0, "Lt. Test"))
    pending = lambda: [r["key"] for r in app.cad.store.q("SELECT key FROM radio_retag_pending")]     # noqa: E731
    app.cad.retag_services(wait=True)
    assert pending() == [key] and key in app.cad.retag_waiting
    report(app, [tg(65001, service_auto="fire", service="fire")])
    app.cad.retag_thread.join(10)
    assert pending() == [] and key not in app.cad.retag_waiting


def test_saved_rows_read_as_last_known_until_a_report_and_carry_no_counts(tmp_path):
    report(start(tmp_path), ROWS)
    app = start(tmp_path)
    st = app.state()
    assert st["talkgroups_last_known"] is True
    assert {(r["count"], r["last"], r["dropped"]) for r in app.hub.talkgroups} == {(0, None, 0)}
    report(app, ROWS)
    assert app.state()["talkgroups_last_known"] is False
    empty = start(tmp_path / "new")
    assert empty.state()["talkgroups_last_known"] is False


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
