"""#1707: how likely a page belongs to which open call, by fixed rules (laterpage.rate, unsure). A rating is shown and
stored; it never joins, hides or closes anything. Synthetic only: made-up streets, names and times."""

from __future__ import annotations

import json

import pytest

from sizeup.cad import laterpage
from sizeup.cad import sources as src
from sizeup.cad.laterpage import CLOSE_SCORES, LIKELY, POSSIBLE, VERY, Open, Page, Rating, rate, unsure
from sizeup.fence import FencedWrite
from sizeup.intel.events import KEEP_EVENTS_S
from tests.test_page_later import Whole, later, phone_title, rigs, scene
from tests.test_page_later import streets  # noqa: F401 - the made-up street map, for every test here
from tests.test_street_only import feed_event

FIRE, WATER = frozenset({"building"}), frozenset({"water"})


def call(i=1, address="44 SAMPLEFORD AVE", disp=0.0, units=("E60",), crosses="", names=(), family=FIRE):
    return Open(i, (address,), disp, True, frozenset(units), crosses, names, family)


def page(said="44 Sampleford Avenue", at=1800.0, text="", units=(), family=FIRE, towns=()):
    return Page(said, at, text, frozenset(units), towns, family)


def got(p, *calls, **kw):
    return [(r.id, r.level, list(r.reasons)) for r in rate(p, calls, **kw)]


@pytest.mark.parametrize("p,c,level,reasons", [
    (page(units=("L31",)), call(units=("L31",)), "very likely",
     ["same address", "L31 is on it", "same kind of call", "dispatched 30 min before"]),
    (page(family=frozenset()), call(), "likely", ["same address", "dispatched 30 min before"]),
    (page(family=frozenset(), at=240.0), call(), "very likely", ["same address", "dispatched 4 min before"]),
    (page("4 Sampleford Avenue"), call(), "likely",
     ["one digit off", "same kind of call", "dispatched 30 min before"]),
    (page("48 Sampleford Avenue"), call(), "likely",                     # "near": neither for nor against
     ["4 numbers away", "same kind of call", "dispatched 30 min before"]),
    (page("52 Sampleford Avenue"), call(), "likely",
     ["8 numbers away", "same kind of call", "dispatched 30 min before"]),
    (page("312 Sampleford Avenue"), call(), "possible",
     ["same street", "same kind of call", "dispatched 30 min before"]),
    (page("7 Modelton Street"), call(crosses="Modelton St and Specimen Pl"), "likely",
     ["cross street", "same kind of call", "dispatched 30 min before"]),
    (page("Sampleford Avenue", family=frozenset()), call(), "possible", ["same street", "dispatched 30 min before"]),
    (page(""), call(), "possible", ["same kind of call", "dispatched 30 min before"]),
    (page(family=WATER, at=9000.0), call(), "likely", ["same address", "another kind of call"]),  # another kind, at the number: lower
    (page(text="we have a second call at 44 Sampleford Avenue", units=("E60",)), call(), "possible",
     ["same address", "E60 is on it", "same kind of call", "dispatched 30 min before", "says another call"]),
    (page("12 Modelton Street", units=("E60", "L31")), call(units=("E60", "L31")), "possible",
     ["E60, L31 on it", "same kind of call", "dispatched 30 min before", "another address"]),
])
def test_one_call(p, c, level, reasons):
    [(_, was, why)] = got(p, c)
    assert (was, why) == (level, reasons)


@pytest.mark.parametrize("p,c", [
    (page("12 Modelton Street"), call()),                                  # nothing speaks for it
    (page("52 Sampleford Avenue", family=WATER), call()),                  # another kind at another number
    (page("312 Sampleford Avenue", family=WATER), call()),
    (page(towns=("Rye Brook",)), call(address="44 SAMPLEFORD AVE, Port Chester")),    # another town
    (page(at=100.0), call(disp=100.0 + 3600.0)),                           # begun long after the page
    (page("", family=frozenset()), call()),                                # only the time: nothing
])
def test_not_listed(p, c, towns):
    assert rate(p, [c]) == []


@pytest.fixture
def towns(monkeypatch):
    for name in ("TOWNS", "TOWN_OF"):
        monkeypatch.setattr(src, name, getattr(src, name))
    src.set_towns(["Port Chester", "Rye Brook"])


# never "very likely" for a neighbouring house, however much else agrees
@pytest.mark.parametrize("p,c,words", [
    (page("49 Sampleford Avenue", at=240.0, units=("E60",)), call(address="47 SAMPLEFORD AVE"), "2 numbers away"),
    (page("45 Sampleford Avenue", at=240.0, units=("E60",)), call(), "1 number away"),
    (page("52 Sampleford Avenue", at=240.0, units=("E60",)), call(), "8 numbers away"),
    (page("7 Modelton Street", at=240.0, units=("E60",)), call(crosses="Modelton St and Specimen Pl"), "cross street"),
    (page("Sampleford Avenue", at=240.0, units=("E60",)), call(), "same street"),
])
def test_close_by_is_at_most_likely(p, c, words):
    [r] = rate(p, [c])
    assert r.level == "likely" and r.score < VERY and r.reasons[0] == words
    [r] = rate(p, [c], last=1)                              # the upgrade rules only asking about it
    assert r.level == "likely"


def test_what_may_be_very_likely():
    def one(p, c, **kw):
        [r] = rate(p, [c], **kw)
        return r.level

    short = page("4 Sampleford Avenue", at=240.0, units=("E60",))         # a digit short: page_call takes it
    assert one(short, call()) == "very likely"
    assert one(page(at=240.0), call(address="42-46 SAMPLEFORD AVE")) == "very likely"
    assert one(page("4444 Sampleford Avenue", at=240.0), call()) == "very likely"          # said twice
    named = call(address="9 MODELTON ST : @SPECIMEN COURT", names=("SPECIMEN COURT",))
    assert one(page("Specimen Court", text="at Specimen Court"), named) == "very likely"
    assert one(page("Specimen Court", text="at Specimen Court", family=frozenset()), named) != "very likely"
    near = page("45 Sampleford Avenue", at=240.0, units=("E60",))
    assert one(near, call(), last=1, chosen=True) == "very likely"


@pytest.mark.parametrize("p,level_,listed", [
    (page(at=1800.0, units=("E60",)), "very likely", True),                    # the same address
    (page("48 Sampleford Avenue", at=1800.0, units=("E60",)), "possible", True),
    (page("", at=1800.0, units=("E60",)), "possible", True),
])
def test_a_county_event_dispatched_well_after_the_page(p, level_, listed):
    [r] = rate(p, [call(disp=1800.0 + 20 * 60)])
    assert r.level == level_ and "dispatched 20 min after" in r.reasons
    assert rate(p, [call(disp=1800.0 + 31 * 60)]) == []


def test_another_towns_page_is_only_possible():
    [r] = rate(page(), [call()], theirs=True)
    assert r.level == "possible" and r.reasons[-1] == "another town's or department's page"


def test_says_upgrade_of_the_last_alarm():
    text = "Port Chester, upgrade of your last alarm, structure fire."
    [r] = rate(page("", text=text, family=frozenset()), [call()], last=1)
    assert r.level == "likely" and r.reasons == ("says upgrade of the last alarm", "dispatched 30 min before")
    assert rate(page("", family=frozenset()), [call()], last=2) == []


def test_named_place():
    c = call(address="9 MODELTON ST : @SPECIMEN COURT", names=("SPECIMEN COURT",))
    [r] = rate(page("Specimen Court", text="at Specimen Court"), [c])
    assert r.reasons[0] == "same named place" and r.level == "very likely"


def test_best_first_three_at_most():
    calls = [call(1, "312 SAMPLEFORD AVE"), call(2, "48 SAMPLEFORD AVE"), call(3), call(4, "52 SAMPLEFORD AVE"),
             call(5, "12 MODELTON ST")]
    assert [r.id for r in rate(page(units=("E60",)), calls)] == [3, 2, 4]


def rating(i, score):
    return Rating(i, laterpage.level(score), score, ())


def test_unsure():
    assert not unsure([])
    assert not unsure([rating(1, VERY)])
    assert unsure([rating(1, VERY - 5)]) and unsure([rating(1, POSSIBLE)])
    assert unsure([rating(1, VERY + CLOSE_SCORES), rating(2, VERY + 1)])
    assert not unsure([rating(1, VERY + CLOSE_SCORES), rating(2, VERY)])
    assert laterpage.level(LIKELY) == "likely" and laterpage.level(POSSIBLE - 1) == ""


# -- the whole path ------------------------------------------------------------------------------------------------------


def stored(rig, ref=None):
    rows = rig.cad.store.q("SELECT * FROM page_ratings WHERE current = 1 ORDER BY ref, score DESC")
    return [r for r in rows if ref is None or r["ref"] == ref]


def shown(rig, iid):
    st = rig.cad.state()
    return next(i for i in st["incidents"] if i["id"] == iid)


def cards(rig, *not_):
    return [i for i in rig.incidents() if i["id"] not in not_]


def ask(tmp_path, mode="pcfd", log=None):
    """A county call, then a page 30 min later at another number: its own card."""
    rig, a = scene(tmp_path, mode)
    rig.at(1800)
    rig.poll()
    if log is not None:
        rig.cad.sources.log = log.append
    before = {i["id"] for i in rig.incidents()}
    rig.page("p2", later(), fresh=True)
    [card] = cards(rig, *before)
    return rig, a, card["id"]


def test_a_pages_own_card_is_rated_and_stored(tmp_path):
    said = []
    rig, a, card = ask(tmp_path, log=said)
    [row] = [r for r in stored(rig) if r["card_id"] == card]
    assert (row["call_id"], row["level"], row["unsure"], row["outcome"]) == (a, "likely", 1, "")   # (water, not alarm)
    assert json.loads(row["reasons"])[0] == "same address"
    [r] = shown(rig, card)["rating"]
    assert r["into"] == a and r["level"] == "likely" and r["merge"] and r["ref"].startswith("#")
    [line] = [x for x in said if " rated: " in x]
    assert "sampleford" not in line.lower() and "water" not in line.lower() and "unsure yes" in line


@pytest.mark.parametrize("mode", ["pcfd", "60control"])
def test_a_joined_page_shows_on_the_call_and_is_joined_by_rule(tmp_path, mode):
    rig, a = scene(tmp_path, mode)
    rig.at(1800)
    rig.poll()
    if mode == "60control":
        rig.page("p2", later(), fresh=True)
        rig.cad.sources.tick()
        assert "rule" in {r["outcome"] for r in stored(rig) if r["call_id"] == a}
    lines = shown(rig, a)["page_ratings"]
    assert lines and all(x["level"] and x["reasons"] and x["at"] for x in lines)


def test_a_person_merges_and_undoes(tmp_path):
    rig, a, card = ask(tmp_path)
    rig.cad.sources.merge_page(card, a, "JD")
    rig.cad.sources.tick()
    assert [(r["outcome"], r["outcome_call"]) for r in stored(rig) if r["card_id"] == card] == [("person", a)]
    assert any(x.get("card") == card for x in shown(rig, a)["page_ratings"])
    rig.cad.sources.unmerge_page(card, "JD")
    rig.cad.sources.tick()
    assert [r["outcome"] for r in stored(rig) if r["card_id"] == card] == ["undone"]


def test_a_dismissed_card_is_dismissed_not_left_alone(tmp_path):
    rig, a, card = ask(tmp_path)
    rig.cad.store.dismiss(card, operator="JD", reason="test")
    rig.cad.sources.tick()
    assert [r["outcome"] for r in stored(rig) if r["card_id"] == card] == ["dismissed"]


def test_an_accepted_card_is_left_alone(tmp_path):
    rig, a, card = ask(tmp_path)
    rig.cad.store.accept(card, operator="JD")
    rig.cad.sources.tick()
    assert [r["outcome"] for r in stored(rig) if r["card_id"] == card] == ["alone"]


def test_a_call_rated_after_the_outcome_settled_gets_it_too(tmp_path):
    rig, a, card = ask(tmp_path)
    rig.cad.sources.merge_page(card, a, "JD")
    rig.cad.sources.tick()
    with rig.cad.store.tx() as db:
        db.execute("INSERT INTO page_ratings (ref, call_id, card_id, level, score, reasons, unsure, at) SELECT ref, 999, "
                   "card_id, level, score, reasons, unsure, at FROM page_ratings WHERE card_id = ?", (card,))
    rig.cad.sources.tick()
    assert {(r["outcome"], r["outcome_call"]) for r in stored(rig) if r["card_id"] == card} == {("person", a)}


def test_a_hub_that_is_not_the_leader_says_nothing(tmp_path, monkeypatch):
    rig, a, card = ask(tmp_path)
    rig.cad.store.dismiss(card, operator="JD", reason="test")
    said = []
    rig.cad.sources.log = said.append

    def fenced():
        raise FencedWrite("standby")

    monkeypatch.setattr(rig.cad.store, "tx", fenced)
    rig.cad.sources._settle_ratings(rig.clock.t)
    assert said == []


def test_the_countys_own_event_splits_it_off(tmp_path):
    rig, a = scene(tmp_path)
    rig.at(1800)
    rig.poll()
    rig.page("p2", later(), fresh=True)
    rig.at(1900)
    rig.poll()
    b = feed_event(rig, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1860)
    rig.cad.sources.tick()
    assert ("split", b) in [(r["outcome"], r["outcome_call"]) for r in stored(rig)]


def test_a_county_event_after_the_page_is_rated_for_the_waiting_card(tmp_path):
    rig, a, card = ask(tmp_path)
    rig.at(1900)
    rig.poll()
    b = feed_event(rig, "B1", "49 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1900)
    assert b != card and rig.cad.store.incident(card)["status"] == "queued"
    assert {a, b} <= {r["call_id"] for r in stored(rig) if r["card_id"] == card}


def test_a_closed_call_is_not_shown(tmp_path):
    rig, a, card = ask(tmp_path)
    with rig.cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = 'closed' WHERE id = ?", (a,))
    assert not shown(rig, card).get("rating")


def test_old_ratings_are_pruned(tmp_path):
    rig, a, card = ask(tmp_path)
    old = {r["ref"] for r in stored(rig)}
    rig.at(KEEP_EVENTS_S + 3600)
    rig.cad.sources.tick()
    assert not [r for r in rig.cad.store.q("SELECT ref FROM page_ratings") if r["ref"] in old]


def outcome_of(rig, a):
    """Everything a page does: the calls, their lines, rigs, alerts and merges."""
    s = rig.cad.store
    alerts = []
    for i in s.q("SELECT id FROM incidents ORDER BY id"):
        try:
            x = phone_title(rig, i["id"])
            alerts.append((x.incident, x.title, x.body, x.raised, x.told_only, str(x.merged_into)))
        except KeyError:
            alerts.append((i["id"], None))
    return (s.q("SELECT id, status, type, subtype, address, source FROM incidents ORDER BY id"),
            s.q("SELECT incident_id, kind, text FROM events ORDER BY id"),
            [sorted(rigs(rig, i["id"])) for i in s.q("SELECT id FROM incidents ORDER BY id")],
            s.q("SELECT card_id, into_id, why, merged_by, nested FROM page_merges ORDER BY card_id, into_id"), alerts)


@pytest.mark.parametrize("mode", ["pcfd", "60control"])
def test_joins_and_alerts_are_the_same_when_the_rating_raises(tmp_path, monkeypatch, mode):
    def run(path, said):
        rig, a = scene(path, mode)
        rig.cad.sources.log = said.append
        rig.at(1800)
        rig.poll()
        rig.page("p2", later(), fresh=True)
        rig.at(1830)
        rig.page("p3", later(where="12 Modelton Street", units="Engine 60, "), fresh=True)
        rig.at(1900)
        rig.poll()
        feed_event(rig, "B1", "47 SAMPLEFORD AVE", (), typ="SERVICE/WATER", dt=1860)
        rig.cad.sources.tick()
        return rig, outcome_of(rig, a)

    for d in ("x", "y"):
        (tmp_path / d).mkdir()
    rig, normal = run(tmp_path / "x", [])
    assert stored(rig)

    def boom(*args, **kw):
        raise RuntimeError("47 Sampleford Avenue")

    monkeypatch.setattr(laterpage, "rate", boom)
    said = []
    rig, broken = run(tmp_path / "y", said)
    assert broken == normal and not stored(rig)
    failed = [x for x in said if "not rated" in x]
    assert failed and not any("Sampleford" in x for x in failed)
