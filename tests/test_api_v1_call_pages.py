"""A call's 60 Control pages in the app's call detail (#1271), as the console shows them on the call. The words are in
the log before the page is processed, as in production (app.py: _page_to_cad before _page_incident). Synthetic only."""
import itertools
import json

from jsonschema import Draft202012Validator

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.serialize import PAGES_MAX, call_pages
from sizeup.api.v1.switches import Switches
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


def page(rig, pid, text, fresh=False):
    """A page as the app takes it: the clip and its words in the log, then the page processed."""
    rig.cad.record_traffic({"id": pid, "start": rig.clock.t, "end": rig.clock.t + 20, "channel": "South 2",
                            "talkgroup": None, "system": "", "source": "South 2", "unit": "60 Control", "rig": "",
                            "radio_id": "", "text": text + " Reply to chief@example.org"})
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
