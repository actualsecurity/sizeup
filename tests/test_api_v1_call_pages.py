"""A call's 60 Control pages in the app's call detail (#1271), as the console shows them on the call. The words are in
the log before the page is processed, as in production (app.py: _page_to_cad before _page_incident). Synthetic only."""
import itertools
import json

import pytest
from jsonschema import Draft202012Validator

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.serialize import PAGES_MAX, call_pages
from sizeup.api.v1.switches import Switches
from sizeup.cad import sources as src
from tests import openapi_spec as oas
from tests.test_incident_sources import Rig
from tests.test_page_feed_score import paging_on
from tests.test_page_nest import FEED_AT, say, streets  # noqa: F401 (streets: the autouse fixture)
from tests.test_street_only import feed_event

DOC = oas.spec()


def app_of(rig):
    ticks = itertools.count(0, 1)
    v1 = V1(switches=Switches(lambda: True, lambda: {"reads": True}), cad=rig.cad,
            resolver=lambda h: Principal("device", "val@example.org"),
            limits=Limits(clock=lambda: float(next(ticks))))
    v1.reads.clock = rig.clock
    return v1


def get(v1, path):
    status, body, _, _ = v1.respond("GET", path, "", {})
    assert status == 200, body
    return json.loads(body)


OURS = [{"a_hz": 600.0, "b_hz": 900.0, "names": ["Port Chester FD"], "ours": True}]
UNNAMED = [{"a_hz": 610.0, "b_hz": 910.0, "names": [], "ours": False}]


def heard(rig, pid, text, tones=(), status="ok"):
    """A clip and its words in the log, as app.py _page_to_cad writes a page (no tones: talk on the paging channel)."""
    rig.cad.record_traffic({"id": pid, "start": rig.clock.t, "end": rig.clock.t + 20, "channel": "South 2",
                            "talkgroup": None, "system": "", "source": "South 2", "unit": "60 Control", "rig": "",
                            "radio_id": "", "text": text, "tones": list(tones), "status": status})


def page(rig, pid, text, fresh=False, tones=OURS):
    """A page as the app takes it: the clip and its words in the log, then the page processed."""
    heard(rig, pid, text + " Reply to chief@example.org", tones)
    return rig.page(pid, text, fresh)["id"]


def why(rig, pid, iid):
    return rig.cad.store.one("SELECT why FROM radio_links WHERE traffic_id = ? AND incident_id = ?", (pid, iid))["why"]


def scene(tmp_path, where):
    rig = Rig(tmp_path)
    a = feed_event(rig, "A1", FEED_AT, ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    return rig, a, page(rig, "p1", say(where))


def pages_of(rig, iid):
    v1 = app_of(rig)                                                    # (a new one: no list cached from before)
    body = get(v1, f"/api/v1/incidents/{iid}")
    schema = oas.response_schema(DOC, "GET", "/api/v1/incidents/{id}", 200)
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(body)]
    listed = next(i for i in get(v1, "/api/v1/incidents")["items"] if i["id"] == str(iid))
    return body["pages"], body["rev"], listed["rev"]


def shown(pages):
    return [(x["opened"], x["nested"], x["incident_id"]) for x in pages]


def test_a_page_after_the_county_call_is_on_it_though_its_words_linked_it_first(tmp_path):
    rig, a, p = scene(tmp_path, "47 Sampleford Avenue")
    assert p == a and why(rig, "p1", a) == "mention"                    # link_pages left it so
    pages, _, _ = pages_of(rig, a)
    assert shown(pages) == [(False, False, None)] and pages[0]["channel"] == "South 2" and pages[0]["type"] != ""
    assert "Sampleford" in pages[0]["text"] and "@" not in pages[0]["text"]


def test_the_page_that_made_a_card_and_its_repeat(tmp_path):
    rig = Rig(tmp_path)
    p = page(rig, "p1", say("12 Patternwood Avenue"))
    rig.at(60)
    assert page(rig, "p2", say("12 Patternwood Avenue")) == p
    pages, _, _ = pages_of(rig, p)
    assert shown(pages) == [(True, False, None), (False, False, None)]


def test_a_nested_page_is_listed_as_unconfirmed_and_its_own_on_its_card(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    assert p != a
    pages, _, _ = pages_of(rig, a)
    assert shown(pages) == [(False, True, str(p))]
    assert shown(pages_of(rig, p)[0]) == [(True, False, None)]


def test_a_nested_page_whose_words_named_the_calls_address_stays_unconfirmed(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    with rig.cad.store.tx() as db:                                       # as heard: the call's address was in it too
        db.execute("INSERT OR IGNORE INTO radio_links (traffic_id, incident_id, why, unit) VALUES ('p1', ?, 'mention', "
                   "'address')", (a,))
    assert shown(pages_of(rig, a)[0]) == [(False, True, str(p))]
    rig.cad.sources.separate_page(p, "Lt. Test")                          # another call, a person said
    assert pages_of(rig, a)[0] == []


def test_separate_takes_it_off_the_call_and_moves_the_revs(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    _, rev, listed = pages_of(rig, a)
    rig.cad.sources.separate_page(p, "Lt. Test")
    pages, after, listed_after = pages_of(rig, a)
    assert pages == [] and after != rev and listed_after != listed


def test_a_merged_page_is_the_calls_own_and_one_taken_off_is_gone(tmp_path):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    _, _, listed = pages_of(rig, a)
    rig.cad.merge(p, {"into": a, "operator": "Lt. Test"})
    assert paging_on(rig) == a
    pages, _, listed_after = pages_of(rig, a)
    assert shown(pages) == [(False, False, None)] and listed_after != listed
    assert len(pages_of(rig, p)[0]) <= 1                                  # the dismissed card: what is still linked
    rig.cad.comms.unlink("p1", a, "Lt. Test")
    assert pages_of(rig, a)[0] == []


def test_pages_that_cannot_be_read_are_left_out_and_nothing_else_fails(tmp_path, monkeypatch):
    rig, a, p = scene(tmp_path, "47 Sampleford Avenue")
    said = []

    def broken(ids):
        raise RuntimeError("made up")
    monkeypatch.setattr(rig.cad.sources, "call_pages", broken)
    v1 = app_of(rig)
    v1.reads.log = said.append
    assert "pages" not in get(v1, f"/api/v1/incidents/{a}")
    assert get(v1, "/api/v1/incidents")["items"] and get(v1, "/api/v1/snapshot")["incidents"]
    assert v1.reads.incident_parts() and said and "RuntimeError" in said[0]


def test_over_the_most_keeps_the_one_that_made_the_call_and_the_newest():
    many = [{"at": float(i), "type": "", "channel": "South 2", "text": "", "opened": i == 0, "nested": False,
             "incident_id": None} for i in range(PAGES_MAX + 10)]
    got = call_pages(many)
    assert len(got) == PAGES_MAX and got[0]["opened"] and got[1]["at"] == 11.0 and got[-1]["at"] == PAGES_MAX + 9


# -- #1371 -------------------------------------------------------------------------------------------------------


@pytest.fixture
def towns():
    """An invented town beside ours, known to the matcher as a listed one is."""
    old = src.TOWNS, src.TOWN_OF, src.TOWN_NAME, src.LISTED

    def add(rig):
        rig.cad.sources._towns()
        src.set_towns(["Port Chester", "Rye Brook", "Sampleton"])
    yield add
    src.TOWNS, src.TOWN_OF, src.TOWN_NAME, src.LISTED = old


def call(tmp_path, towns):
    rig = Rig(tmp_path)
    towns(rig)
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE, PORT CHESTER", ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    return rig, a


THERE = "Engine company, 47 Sampleford Avenue{}, commercial alarm."


@pytest.mark.parametrize("tones, where, listed", [
    ((), "", False),                             # talk that names the address is no page
    ((), ", Port Chester", False),
    (UNNAMED, "", False),                        # whose page: it can't be told
    (UNNAMED, " in Sampleton", False),           # the same street address, another town
    (UNNAMED, ", Port Chester", True),           # its words put it in the call's town
    (OURS, "", True),                            # our tones, as paging takes them
    (OURS, " in Sampleton", False),              # ... but the words say another town
])
def test_a_page_linked_by_its_words_is_listed_only_when_it_is_this_calls(tmp_path, towns, tones, where, listed):
    rig, a = call(tmp_path, towns)
    heard(rig, "x1", THERE.format(where), tones)
    assert why(rig, "x1", a) == "mention"
    assert bool(pages_of(rig, a)[0]) is listed
    rig.cad.comms.unlink("x1", a, "Lt. Test")
    rig.cad.comms.link("x1", a, "Lt. Test")      # a person put it there: listed, whatever it is
    assert pages_of(rig, a)[0]


def test_the_voice_half_of_our_tones_only_page_is_listed(tmp_path, towns):
    rig, a = call(tmp_path, towns)
    heard(rig, "t1", "", OURS, status="no_voice")
    rig.cad.comms.link_pages(a, ["t1"])
    rig.at(95)
    heard(rig, "v1", THERE.format(""))
    assert why(rig, "v1", a) == "mention"
    assert len(pages_of(rig, a)[0]) == 2


def test_another_events_page_is_not_shown_from_a_card_inside_the_call(tmp_path, monkeypatch):
    rig, a, p = scene(tmp_path, "47 Dummerford Avenue")
    b = feed_event(rig, "B1", "9 MODELTON ST", ("PCFD",), typ="ALARM/COMM")
    # today a card with any link but a page's is shown as a full card (_touched_page), so only this reaches it
    monkeypatch.setattr(rig.cad.sources, "_touched_page", lambda iid, ref: False)
    heard(rig, "o1", "47 Dummerford Avenue.", OURS)
    assert why(rig, "o1", p) == "mention" and len(pages_of(rig, a)[0]) == 2
    rig.cad.comms.link_pages(b, ["o1"])
    assert shown(pages_of(rig, a)[0]) == [(False, True, str(p))]


@pytest.mark.parametrize("data", ["not json", "[1]", '{"pages": 5}', '{"f": "x", "type_heard": "Fire"}'])
def test_one_unreadable_report_takes_no_other_calls_pages(tmp_path, data):
    rig, a, p = scene(tmp_path, "47 Sampleford Avenue")
    b = feed_event(rig, "B1", "9 MODELTON ST", ("PCFD",), typ="ALARM/COMM")
    heard(rig, "o1", "Commercial alarm.", OURS)
    rig.cad.comms.link_pages(b, ["o1"])
    with rig.cad.store.tx() as db:
        db.execute("INSERT INTO source_reports (source, ref, rank, incident_id, first_seen, updated_at, data) "
                   "VALUES ('paging', 'bad', 1000, ?, ?, ?, ?)", (b, rig.clock.t, rig.clock.t, data))
    got = rig.cad.sources.call_pages([a, b])
    assert len(got[a]) == 1 and len(got[b]) == 1
    assert len(pages_of(rig, a)[0]) == 1                                  # ... and as the app reads it


def test_the_other_event_check_does_not_grow_with_history(tmp_path, towns):
    rig, a = call(tmp_path, towns)
    heard(rig, "x1", THERE.format(""), OURS)     # linked by its words: the check runs

    def work() -> int:
        steps = [0]

        def count():
            steps[0] += 1
        rig.cad.store.db.set_progress_handler(count, 100)
        try:
            assert rig.cad.sources.call_pages([a])[a]
        finally:
            rig.cad.store.db.set_progress_handler(None, 0)
        return steps[0]
    before = work()
    old = rig.clock.t - 30 * 86400
    with rig.cad.store.tx() as db:
        db.executemany("INSERT INTO source_reports (source, ref, rank, incident_id, first_seen, updated_at, data) "
                       "VALUES ('paging', ?, 1000, ?, ?, ?, ?)",
                       [(f"old{i}", a + 999, old - i, old, '{"pages": ["y"]}') for i in range(3000)])
    assert work() <= before + 5


def elsewhere_call(tmp_path, towns):
    """A call of ours in another town (mutual aid), its page processed: no town said."""
    rig = Rig(tmp_path)
    towns(rig)
    a = feed_event(rig, "A1", "47 SAMPLEFORD AVE, SAMPLETON", ("PCFD",), typ="ALARM/COMM")
    rig.at(70)
    assert page(rig, "p1", THERE.format("")) == a
    return rig, a


def test_repeats_of_the_calls_own_page_on_a_call_out_of_town_are_listed(tmp_path, towns):
    rig, a = elsewhere_call(tmp_path, towns)
    for n, pid in ((130, "p2"), (190, "p3")):
        rig.at(n)
        page(rig, pid, THERE.format(""))
    assert len(pages_of(rig, a)[0]) == 3
    rig.at(220)
    heard(rig, "x1", "Engine company, 47 Sampleford Avenue, cross of Modelton Street.", OURS)
    assert why(rig, "x1", a) == "mention" and len(pages_of(rig, a)[0]) == 4
    heard(rig, "x2", THERE.format(", Port Chester"), OURS)      # another town said
    rye = [dict(OURS[0], names=["Rye Brook FD"])]
    heard(rig, "x3", THERE.format(""), rye)                    # other tones than the call's own page had
    assert why(rig, "x2", a) == why(rig, "x3", a) == "mention" and len(pages_of(rig, a)[0]) == 4


def test_a_clip_is_weighed_once_until_something_it_depends_on_changes(tmp_path, towns, monkeypatch):
    rig, a = call(tmp_path, towns)
    heard(rig, "x1", THERE.format(", Port Chester"), UNNAMED)
    weighed, real = [], rig.cad.sources._evidence

    def counting(*args, **kw):
        weighed.append(1)
        return real(*args, **kw)
    monkeypatch.setattr(rig.cad.sources, "_evidence", counting)

    def listed() -> bool:
        return bool(rig.cad.sources.call_pages([a]))
    assert listed() and listed() and len(weighed) == 1
    with rig.cad.store.tx() as db:                             # the clip's words
        db.execute("UPDATE radio_traffic SET text = ? WHERE id = 'x1'", (THERE.format(" in Sampleton"),))
    assert not listed() and not listed() and len(weighed) == 2
    with rig.cad.store.tx() as db:                             # the call, and its feed's report
        db.execute("UPDATE incidents SET address = ?, address_raw = ? WHERE id = ?", ("47 Sampleford Ave, Sampleton",) * 2 + (a,))
        db.execute("UPDATE source_reports SET data = replace(data, 'PORT CHESTER', 'SAMPLETON') WHERE source = 'county'")
    assert listed() and len(weighed) == 3
    with rig.cad.store.tx() as db:
        db.execute("UPDATE radio_traffic SET text = ? WHERE id = 'x1'", (THERE.format(", Sampleton, to Farwell"),))
    assert listed() and listed() and len(weighed) == 4
    src.set_towns(["Port Chester", "Rye Brook", "Sampleton", "Farwell"])      # the lists
    assert not listed() and len(weighed) == 5


def test_the_kept_answers_are_bounded(tmp_path, towns, monkeypatch):
    monkeypatch.setattr(src, "LOOSE_CACHE", 2)
    rig, a = call(tmp_path, towns)
    for n in range(4):
        heard(rig, f"x{n}", THERE.format(""), OURS)
    assert len(rig.cad.sources.call_pages([a])[a]) == 4 and len(rig.cad.sources._loose) == 2


def test_without_the_index_the_pages_are_still_listed(tmp_path, towns):
    rig, a = call(tmp_path, towns)
    heard(rig, "x1", THERE.format(""), OURS)
    with rig.cad.store.tx() as db:
        db.execute("DROP INDEX source_reports_paged")
    assert len(rig.cad.sources.call_pages([a])[a]) == 1
