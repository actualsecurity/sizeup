"""Every channel with Alerts on is read by intel (#1765): the "other_agencies" pack reads what no police or EMS pack does,
rules.reads() / engine.channels() say what reads a channel and what it can raise, and nothing of it alerts.

Held here, over the public talkgroups files of every system:
  - a talkgroup at tier alert is read by a pack with rules for every kind of job (never the highway pack alone),
    whatever service an admin gives it, and so is one of a system that is not there yet;
  - it is never read twice by two packs with the same rules;
  - what it raises is noted (log): no push, and no push source for speech-to-text;
  - what Settings is told: prealert, note or nothing, and why.

Synthetic only (this repository is public): invented sentences. Talkgroup numbers are the public files'."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from sizeup import sourcekeys, tiers
from sizeup.intel import rules as rules_mod
from tests.test_intel import row
from tests.test_intel_push_sources import OURS, engine, prefs

SYSTEMS = Path(__file__).resolve().parents[1] / "deploy" / "trunk-recorder" / "systems"
BRIGADE, OEM, REGIONAL = "p25:mrrs:9121", "p25:mrrs:9128", "p25:mrrs:9406"          # a railroad's, the state's


def talkgroups() -> list[tuple[str, str, dict]]:
    """(system, source key, the file's row) of every talkgroup of every system beside the county's."""
    out = []
    for f in sorted(SYSTEMS.glob("*/talkgroups.csv")):
        with f.open() as fh:
            out += [(f.parent.name, sourcekeys.p25(f.parent.name, int(r["Decimal"])), r) for r in csv.DictReader(fh)]
    return out


def as_row(system: str, key: str, service: str, tier: str = tiers.ALERT) -> dict:
    return {"source": key, "system": system, "service": service, "tier": tier}


def readers(r: dict) -> list:
    return [p for p in rules_mod.load_packs() if p.in_scope(r) and not p.hw]


# -- nobody's channel ------------------------------------------------------------------------------------------------

def test_every_talkgroup_of_every_system_with_alerts_on_is_read_whatever_its_service():
    packs = rules_mod.load_packs()
    every = [*talkgroups(), ("another", "p25:another:1", {}), ("another", "p25:another:2", {"Service": "police"})]
    assert len(every) >= 20
    for system, key, _r in every:
        for service in ("", *sourcekeys.SERVICES, "a service of later"):
            d = rules_mod.reads(packs, as_row(system, key, service))
            assert d["can"] in ("prealert", "note") and d["packs"], (key, service)


def test_the_dispatch_rules_are_there_for_every_one_but_an_ems_channel_and_never_twice():
    """The police pack's rules are the ones for every kind of job; an EMS channel has the EMS pack's."""
    for system, key, _r in talkgroups():
        for service in sourcekeys.SERVICES:
            got = [p for p in readers(as_row(system, key, service)) if p.src.get("rules_from") == "police" or p.name == "police"]
            assert len(got) == (0 if service == "ems" else 1), (key, service, [p.name for p in got])


def test_a_channel_with_alerts_off_is_not_the_catch_alls():
    for tier in (tiers.TRANSCRIBE, tiers.RECORD, tiers.IGNORE, tiers.ACTIVITY, ""):
        assert "other_agencies" not in [p.name for p in readers(as_row("mrrs", REGIONAL, "other", tier))]
    assert "other_agencies" not in [p.name for p in readers(as_row("westchester", "p25:westchester:339", "other"))]


@pytest.mark.parametrize("source, service, want", [
    (BRIGADE, "transit", ["other_agencies"]),
    (BRIGADE, "fire", ["ems", "fire", "other_agencies"]),                  # an admin set it to fire
    (OEM, "transit", ["other_agencies"]),
    (REGIONAL, "other", ["other_agencies"]),
    ("p25:mrrs:9048", "police", ["neighbor_police"]),
    ("p25:mrrs:9211", "police", ["police"]),
    ("p25:mrrs:9570", "ems", ["ems"]),
])
def test_who_reads_what(source, service, want):
    assert [p.name for p in readers(as_row("mrrs", source, service))] == want


@pytest.mark.parametrize("bad", [{"other_agencies": []}, {"neighbor_police": "police"}, ["police"]])
def test_a_bad_rest_of_says_why(bad):
    srcs = [dict(d, scope={**d["scope"], "rest_of": bad}) if d["name"] == "other_agencies" else d
            for d in rules_mod.read_files()]
    with pytest.raises(ValueError, match="rest_of"):
        rules_mod.load_packs(srcs)


# -- noted, never an alert ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("source, service", [(BRIGADE, "transit"), (BRIGADE, "fire"), (OEM, "transit"), (REGIONAL, "other")])
@pytest.mark.parametrize("text, category", [
    ("Respond to 12 Example Road, smoke coming from the house.", "fire_report"),
    ("Respond to 12 Example Road, male barricaded inside.", "barricade"),
])
def test_what_it_says_is_noted_and_never_pushed(source, service, text, category):
    e, _cfg = engine()
    e.feed(row("t1", text, e.clock(), **{**as_row("mrrs", source, service), "talkgroup": int(source.rsplit(":", 1)[1])}))
    evs = [ev for ev in e.events.all() if ev.pack == "other_agencies"]
    assert [ev.category for ev in evs] == [category] and evs[0].mode == "log"
    assert not [d for _ev, d in e.sink.pushes if d.would_push]


def test_an_alerts_switch_makes_no_push_source():
    e, _cfg = engine()
    known = e.sources()
    e.sources = lambda: [dict(r, tier=tiers.ALERT) if r["tier"] else r for r in known]
    assert e.push_sources()[0] == OURS


# -- what Settings is told ----------------------------------------------------------------------------------------------

def test_channels_says_who_reads_each_and_what_it_can_raise_now_and_with_alerts_on():
    e, cfg = engine()
    got = e.channels()
    assert set(got) == {r["source"] for r in e.sources()}
    pd = got["p25:mrrs:9211"]
    assert (pd["can"], pd["why"], [p["label"] for p in pd["packs"]]) == ("prealert", "", ["PD"])
    area = got["p25:mrrs:9048"]
    assert (area["can"], area["why"], area["crashes"]) == ("note", "log", True)
    assert [p["label"] for p in area["packs"]] == ["Area PD"] == [p["label"] for p in area["on"]["packs"]]
    for key in (OEM, REGIONAL):                            # transcribed, Alerts off: nobody reads it; on: noted
        assert (got[key]["can"], got[key]["why"]) == ("nothing", "unread")
        assert (got[key]["on"]["can"], [p["name"] for p in got[key]["on"]["packs"]]) == ("note", ["other_agencies"])
    assert (got["p25:mrrs:6091"]["can"], got["p25:mrrs:6091"]["why"]) == ("nothing", "no_text")       # recorded only
    assert got["p25:westchester:307"]["can"] == "note" and "on" not in got["p25:westchester:307"]     # no switch there
    cfg["intel_packs"] = {"neighbor_police": {"mode": "off"}}
    e.reload()
    assert (e.channels()["p25:mrrs:9048"]["can"], e.channels()["p25:mrrs:9048"]["why"]) == ("nothing", "off")


def test_channels_follows_the_intel_switches():
    e, cfg = engine()
    cfg["intel"] = {"push": False}
    e.reload()
    assert (e.channels()["p25:mrrs:9211"]["can"], e.channels()["p25:mrrs:9211"]["why"]) == ("note", "pushes_off")
    cfg["intel"] = {"enabled": False}
    e.reload()
    assert {(c["can"], c["why"]) for c in e.channels().values()} == {("nothing", "intel_off")}
    e.sources = None
    assert e.channels() == {}


def test_no_service_moves_a_switched_on_channel_out_of_every_pack():
    """The admins' service for a source (Settings) is what the row carries: each choice is still read."""
    e, _cfg = engine()
    tg = prefs()
    assert {r["source"] for r in tg.state() if r["system"] == "mrrs"} <= set(e.channels())
    for key, c in e.channels().items():
        if "on" in c:
            assert c["on"]["can"] != "nothing", key
