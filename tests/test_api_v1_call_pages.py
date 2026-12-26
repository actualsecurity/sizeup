"""A call's 60 Control pages in the app's call detail (#1271), as the console shows them on the call. Synthetic only."""
import itertools

from jsonschema import Draft202012Validator

from sizeup.api.v1.handler import V1
from sizeup.api.v1.limits import Limits
from sizeup.api.v1.principal import Principal
from sizeup.api.v1.serialize import PAGES_MAX, call_pages
from sizeup.api.v1.switches import Switches
from tests import openapi_spec as oas
from tests.test_page_nest import say, scene, streets  # noqa: F401 (streets: the autouse fixture)
from tests.test_page_feed_score import paging_on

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
    return __import__("json").loads(body)


def heard(rig, pid, text):
    rig.cad.record_traffic({"id": pid, "start": rig.clock.t, "end": rig.clock.t + 20, "channel": "South 2",
                            "talkgroup": None, "system": "", "source": "South 2", "unit": "", "rig": "", "radio_id": "",
                            "text": ""})
    with rig.cad.store.tx() as db:        # (the words after: as heard here they would also be a mention of the address)
        db.execute("UPDATE radio_traffic SET text = ? WHERE id = ?", (text, pid))


def pages_of(rig, iid, fresh=True):
    v1 = app_of(rig)                                                    # (a new one: no list cached from before)
    body = get(v1, f"/api/v1/incidents/{iid}")
    schema = oas.response_schema(DOC, "GET", "/api/v1/incidents/{id}", 200)
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(body)]
    listed = next(i for i in get(v1, "/api/v1/incidents")["items"] if i["id"] == str(iid))
    return body["pages"], body["rev"], listed["rev"]


def nested_scene(tmp_path, where="47 Dummerford Avenue"):
    """The county's call, then a page read with another address: its own card, shown inside the call."""
    rig, a, p = scene(tmp_path, where)
    heard(rig, "p1", say(where) + " Reply to chief@example.org")
    rig.cad.comms.link_pages(p, ["p1"])
    return rig, a, p


def test_a_nested_page_is_listed_as_unconfirmed_with_its_own_card_and_scrubbed(tmp_path):
    rig, a, p = nested_scene(tmp_path)
    pages, _, _ = pages_of(rig, a)
    assert [(x["opened"], x["nested"], x["incident_id"], x["channel"]) for x in pages] == [(False, True, str(p), "South 2")]
    assert "47 Dummerford Avenue" in pages[0]["text"] and "@" not in pages[0]["text"]
    own, _, _ = pages_of(rig, p)                                        # on its own card it is the page that made it
    assert [(x["opened"], x["nested"], x["incident_id"]) for x in own] == [(True, False, None)]
    assert own[0]["type"] != ""


def test_separate_takes_it_off_the_call_and_moves_the_revs(tmp_path):
    rig, a, p = nested_scene(tmp_path)
    _, rev, listed = pages_of(rig, a)
    rig.cad.sources.separate_page(p, "Lt. Test")
    pages, after, listed_after = pages_of(rig, a)
    assert pages == [] and after != rev and listed_after != listed


def test_a_merged_page_is_the_calls_own_and_one_taken_off_is_gone(tmp_path):
    rig, a, p = nested_scene(tmp_path)
    _, _, listed = pages_of(rig, a)
    rig.cad.merge(p, {"into": a, "operator": "Lt. Test"})
    assert paging_on(rig) == a
    pages, _, listed_after = pages_of(rig, a)
    assert [(x["opened"], x["nested"], x["incident_id"]) for x in pages] == [(False, False, None)]
    assert listed_after != listed
    rig.cad.comms.unlink("p1", a, "Lt. Test")
    assert pages_of(rig, a)[0] == []


def test_over_the_most_keeps_the_one_that_made_the_call_and_the_newest():
    many = [{"at": float(i), "type": "", "channel": "South 2", "text": "", "opened": i == 0, "nested": False,
             "incident_id": None} for i in range(PAGES_MAX + 10)]
    got = call_pages(many)
    assert len(got) == PAGES_MAX and got[0]["opened"] and got[1]["at"] == 11.0 and got[-1]["at"] == PAGES_MAX + 9
