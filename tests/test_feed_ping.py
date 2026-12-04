"""The ntfy pre-alert for a new county-feed incident (sizeup/cad/feedping.py), and the hook that calls it.

HARD RULE: type and address only, never comments, caller, units, times or ids (admin decision 2026-12-03). The body leads
with the type: "Notification, Water, 12 Example St". Synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sizeup.cad import feedping
from sizeup.cad.feedping import FeedPing, NO_TYPE, TITLE, text
from tests.test_incident_sources import Rig, T0

@pytest.fixture(autouse=True)
def no_street_lists(monkeypatch):
    """No street lists unless a test loads them: another test's (set_streets is module state) would make every
    invented street here unknown, so never said."""
    from sizeup.cad import sources
    monkeypatch.setattr(sources, "STREETS", {})
    monkeypatch.setattr(sources, "_UNINDEXED", frozenset())


SECRETS = ("Zelda Quimby", "555-0142", "gate code 7731", "ENGINE-ZZ9", "LADDER-QQ4", "ZQ-9917", "14:30", "1430", "Cross at Fake")


class FakeNotifier:
    enabled = True

    def __init__(self):
        self.sent = []

    def send(self, title, body, priority=3, tags=(), click="", who=None, **kw):
        self.sent.append(dict(title=title, body=body, priority=priority, tags=list(tags), click=click, who=who, kw=kw))
        return True


class Sched:
    def __init__(self):
        self.jobs = []

    def __call__(self, delay, fn):
        self.jobs.append((delay, fn))


def make(clock):
    n, s = FakeNotifier(), Sched()
    return FeedPing(n, "https://sizeup.example", clock=lambda: clock[0], log=lambda m: None, schedule=s), n, s


def test_the_push_is_the_type_and_the_address_only():
    clock = [1000.0]
    p, n, _ = make(clock)
    p.ping("Alarm", "Commercial", "12 Example Ave Apt 3")
    [m] = n.sent
    assert (m["title"], m["body"]) == (TITLE, "Alarm, Commercial, 12 Example Ave Apt 3") and TITLE == "Incoming page"
    assert m["click"] == "https://sizeup.example/cad" and m["who"] is None and m["priority"] == 4 and m["tags"] == ["bell"]
    assert not m["kw"]
    import inspect
    assert list(inspect.signature(FeedPing.ping).parameters) == ["self", "type_", "subtype", "address"]   # only those


def test_the_body_is_type_then_subtype_then_address_each_missing_part_left_out():
    assert text("Notification", "Water", "12 Example St, Testville") == "Notification, Water, 12 Example St, Testville"
    assert text("Notification", "", "12 Example St") == "Notification, 12 Example St"          # no subtype
    assert text("Notification", "Water", "") == "Notification, Water"                          # no address
    assert text("Notification", "Water", "   ") == "Notification, Water"
    assert text("", "Water", "12 Example St") == "Water, 12 Example St"                         # no type
    assert text("", "", "1 Fake St") == "1 Fake St"
    assert text(None, None, None) == text("", "", "") == NO_TYPE                                 # nothing: the generic text


def test_a_subtype_that_is_the_type_again_is_said_once():
    assert text("Alarm", "Alarm", "12 Example St") == "Alarm, 12 Example St"
    assert text("Alarm", "  aLaRm ", "12 Example St") == "Alarm, 12 Example St"                 # case and spaces aside
    assert text("Alarm", "Alarms", "12 Example St") == "Alarm, Alarms, 12 Example St"           # only the same word


def test_missing_parts_reach_the_push_left_out():
    p, n, _ = make([0.0])
    p.ping("", "", "")
    p.ping(None, None, "1 Fake St")
    p.ping("MVA", "", "  ")
    assert [m["body"] for m in n.sent] == [NO_TYPE, "1 Fake St", "MVA"]


def test_text_is_one_line_printable_and_capped():
    p, n, _ = make([0.0])
    p.ping("Fire\x00\x1b[31m\n\rAlarm", "Sub" + "y" * 500, "9 Fake St\t" + "x" * 500)
    body = n.sent[0]["body"]
    assert "\n" not in body and "\x00" not in body and "\x1b" not in body and "\t" not in body
    t, s, a = body.split(", ")
    assert len(t) <= 200 and len(s) <= 200 and len(a) <= 120 and t.startswith("Fire") and a.startswith("9 Fake St")


def test_each_incident_is_its_own_push_up_to_the_cap_then_one_summary():
    clock = [1000.0]
    p, n, s = make(clock)
    for i in range(6):
        p.ping("MVA", "", f"{i} Fake St")
        clock[0] += 1
    assert len(n.sent) == 6 and not s.jobs and n.sent[5]["body"] == "MVA, 5 Fake St"
    for i in range(4):
        p.ping("MVA", "", f"{i} Hidden Rd")
        clock[0] += 1
    assert len(n.sent) == 6 and len(s.jobs) == 1               # held, one timer
    delay, fn = s.jobs[0]
    clock[0] += delay
    fn()
    assert len(n.sent) == 7 and n.sent[6]["body"] == "+4 more incoming"
    assert all("Hidden" not in m["body"] for m in n.sent)      # the held ones' text is not kept
    clock[0] += 120
    p.ping("MVA", "", "7 Fake St")                                  # a quiet minute later: at once
    assert len(n.sent) == 8


def test_off_without_a_topic_and_never_raises():
    clock = [0.0]
    p, n, _ = make(clock)
    n.enabled = False
    p.ping("MVA", "", "1 Fake St")
    assert n.sent == []
    p.notifier = None
    p.ping("MVA", "", "1 Fake St")

    class Boom(FakeNotifier):
        def send(self, *a, **k):
            raise RuntimeError("ZQ-9917 12 Example Ave")
    lines = []
    q = FeedPing(Boom(), "", clock=lambda: 5.0, log=lines.append, schedule=Sched())
    q.ping("ALARM", "", "12 Example Ave")
    assert lines == ["feed pre-alert: not sent: RuntimeError"]       # the class, never the message


def test_the_log_never_has_the_type_or_the_address():
    lines = []
    FeedPing(FakeNotifier(), "", clock=lambda: 5.0, log=lines.append, schedule=Sched()).ping("Zebra Fire", "Quux", "77 Quux Blvd")
    assert lines == ["feed pre-alert: sent"]


def test_a_new_feed_incident_pings_once_with_type_and_address_and_nothing_else(tmp_path):
    rig = Rig(tmp_path)
    clock = [rig.clock()]
    n = FakeNotifier()
    lines = []
    ping = FeedPing(n, "https://sizeup.example", clock=lambda: clock[0], log=lines.append, schedule=Sched())
    rig.cad.sources.on_new_feed = ping.ping
    rig.feed.put("ZQ-9917", type="ALARM/COMM", location="12 EXAMPLE AVE", units=("ENGINE-ZZ9", "LADDER-QQ4"),
                 times={"dispatched": T0},
                 comments=((T0 + 5, "Caller Zelda Quimby 555-0142, gate code 7731"),),
                 extra={"caller": "Zelda Quimby", "phone": "555-0142", "cross": "Cross at Fake St"})
    rig.poll()
    assert len(n.sent) == 1
    m = n.sent[0]
    inc = rig.incidents()[0]
    L = rig.cad.lists
    assert (inc["type"], inc["subtype"]) == ("ALARM", "COMM")
    assert m["body"] == f"Alarm, Commercial, {inc['address']}" and m["title"] == "Incoming page"
    assert L.name("event_types", "ALARM") == "Alarm" and L.name("event_subtypes", "COMM") == "Commercial"
    blob = json.dumps(m)
    for sec in SECRETS:
        assert sec not in blob, sec
    assert str(inc["source_ref"]) not in blob and "feed:" not in blob
    assert all("Alarm" not in l and inc["address"] not in l for l in lines)
    rig.at(60)
    clock[0] = rig.clock()
    rig.feed.change("ZQ-9917", units=("ENGINE-ZZ9", "LADDER-QQ4", "E62"))
    rig.poll()
    assert len(n.sent) == 1 and len(rig.incidents()) == 1          # an update: no second ping
    rig.at(200)
    clock[0] = rig.clock()
    rig.feed.put("ZQ-9918", type="MVA", location="400 SAMPLE ST", units=("E62",), times={"dispatched": T0 + 200})
    rig.poll()
    assert len(n.sent) == 2


def test_an_old_call_first_seen_late_is_never_pushed(tmp_path):
    rig = Rig(tmp_path)
    n = FakeNotifier()
    ping = FeedPing(n, "", clock=lambda: rig.clock(), log=lambda m: None, schedule=Sched())
    rig.cad.sources.on_new_feed = ping.ping
    rig.at(3600)                                                    # an hour after its dispatch: a restart, an outage
    rig.feed.put("ZQ-9919", type="MVA", location="400 SAMPLE ST", units=("E62",), times={"dispatched": T0})
    rig.poll()
    assert len(rig.incidents()) == 1 and n.sent == []


def test_the_hook_passes_the_unit_with_the_address_and_a_failing_hook_never_stops_the_incident(tmp_path):
    rig = Rig(tmp_path)
    got = []
    rig.cad.sources.on_new_feed = lambda t, s, a: got.append((t, s, a))
    rig.feed.put("ZQ-9920", type="MVA", location="12 EXAMPLE AVE :APT 3B", times={"dispatched": T0})
    rig.poll()
    [(t, s, a)] = got
    assert t == "MVA" and s == "" and "Apt 3B" in a and "12" in a

    def boom(t, s, a):
        raise RuntimeError("x")
    rig.cad.sources.on_new_feed = boom
    rig.feed.put("ZQ-9921", type="MVA", location="400 SAMPLE ST", times={"dispatched": T0})
    rig.poll()
    assert len(rig.incidents()) == 2


def test_feedping_imports_nothing_of_the_cad():
    src = open(feedping.__file__).read()
    assert "from sizeup" not in src and "import sizeup" not in src


def test_the_app_wires_the_ping_to_the_sources(tmp_path):
    from dataclasses import replace
    from sizeup.app import App
    from tests.appcfg import cfg
    app = App(replace(cfg(tmp_path), alerts_ntfy_topic="sample-alert-topic-0000"))
    try:
        assert app.cad.sources.on_new_feed.__self__.__class__ is FeedPing
    finally:
        getattr(app, "close", lambda: None)()


def test_a_failed_schedule_never_raises_and_a_later_window_pushes_again():
    clock = [1000.0]
    n = FakeNotifier()

    def bad(delay, fn):
        raise RuntimeError("can't start new thread")
    p = FeedPing(n, "", clock=lambda: clock[0], log=lambda m: None, schedule=bad, cap=1)
    p.ping("A", "", "1 Fake St")
    p.ping("B", "", "2 Fake St")                   # held; the schedule fails (logged, never raised)
    assert len(n.sent) == 1
    clock[0] += 61
    p.ping("C", "", "3 Fake St")
    assert len(n.sent) == 2


def test_a_failed_schedule_is_not_stuck_and_the_summary_comes_later():
    clock = [1000.0]
    n = FakeNotifier()
    calls = []

    def flaky(delay, fn):
        calls.append(fn)
        if len(calls) == 1:
            raise RuntimeError("can't start new thread")
    p = FeedPing(n, "", clock=lambda: clock[0], log=lambda m: None, schedule=flaky, cap=1)
    p.ping("A", "", "1 Fake St")
    p.ping("B", "", "2 Fake St")
    assert not p.waiting
    p.ping("C", "", "3 Fake St")                   # held again; the schedule works now
    assert p.waiting and len(calls) == 2
    clock[0] += 61
    calls[1]()
    assert n.sent[-1]["body"] == "+2 more incoming"


def test_the_hook_passes_the_type_and_subtype_names_and_nothing_else_of_the_event(tmp_path):
    """The primary type (the incident's type) and the subtype (its subtype), as the console names them, then the
    address: never the comments, caller, units, times or the event's id, however much of them the feed sends."""
    rig = Rig(tmp_path)
    got = []
    rig.cad.sources.on_new_feed = lambda *a: got.append(a)
    rig.feed.put("ZQ-9922", type="NOTIF/WATER", location="12 EXAMPLE ST", units=("ENGINE-ZZ9",),
                 times={"dispatched": T0}, comments=((T0 + 5, "Caller Zelda Quimby 555-0142 at 14:30"),),
                 extra={"caller": "Zelda Quimby", "phone": "555-0142", "cross": "Cross at Fake St"})
    rig.poll()
    [args] = got
    inc = rig.incidents()[0]
    assert (inc["type"], inc["subtype"]) == ("NOTIF", "WATER")
    assert args == ("Notification", "Water", inc["address"])
    assert text(*args) == f"Notification, Water, {inc['address']}"
    blob = json.dumps(args)
    for sec in SECRETS:
        assert sec not in blob, sec


# -- the push says only what parsed (sources.alert_location), never the feed's location as given ----------------------
FREE = "CALLER REPORTS SMOKE BEHIND THE BARN"
# (location, what the alert may say): every word of it from the parse; anything else of the text never
PARSED = [
    ("12 EXAMPLE AVE", "12 Example Ave"),
    ("12 EXAMPLE AVE : @SAMPLE PLACE", "12 Example Ave"),           # a place nobody listed: never said
    ("@SAMPLE SCHOOL", ""),
    ("@SAMPLE SCHOOL (12 EXAMPLE AVE)", "12 Example Ave"),
    ("12 EXAMPLE AVE APT C", "12 Example Ave, Apt C"),
    ("12 EXAMPLE AVE #5", "12 Example Ave, #5"),
    ("12 EXAMPLE AVE NY", "12 Example Ave"),                          # a state code: left out
    ("12 NORTH EXAMPLE AVENUE APT 3B", "12 North Example Avenue, Apt 3B"),
    ("12 EXAMPLE AVE :APT 3B", "12 Example Ave, Apt 3B"),
    ("12 EXAMPLE AVE 3RD FL", "12 Example Ave, Fl 3"),
    ("EXAMPLE AVE & SAMPLE ST", "Example Ave & Sample St"),
    ("I-999 SB MM 5.7", "I-999 SB MM 5.7"),
    # cut or bracketed text: the street alone
    ("12 EXAMPLE ST : CALLER SAYS SMOKE", "12 Example St"),
    ("12 EXAMPLE AVE (SMOKE SHOWING)", "12 Example Ave"),
    ("12 EXAMPLE AVE [CALLER IS NEIGHBOR]", "12 Example Ave"),
    ("12 EXAMPLE AVE - SMOKE IN BASEMENT", "12 Example Ave"),
    ("12 EXAMPLE AVE; CALLER SAYS SMOKE", "12 Example Ave"),
    ("12 EXAMPLE AVE, CALLER SAYS SMOKE", "12 Example Ave"),
    # free text: nothing at all
    (FREE, ""),
    ("12 EXAMPLE ST CALLER REPORTS SMOKE", ""),
    ("12 EXAMPLE ST OTHERTOWN APT 3 SMOKE", ""),
    ("12 EXAMPLE ST APT 3 SMOKE", ""),
    ("CALLER @ HOME SAYS SMOKE", ""),
    ("PT FELL @ HOME", ""),
    ("@-", ""),
    ("SMOKE ST", ""),
    ("BURNING CAR ST", ""),
    ("CAR ON FIRE HWY", ""),
    ("OUTSIDE FIRE: EXAMPLE ST", ""),
    ("SMOKE & FIRE ST", ""),
    # an "@" place's free words, a unit's word for an identifier, a sentence ending in a suffix (re-check 2)
    ("@SAMPLE SCHOOL CALLER SAYS SMOKE", ""),
    ("12 EXAMPLE ST : @CALLER SAYS SMOKE", "12 Example St"),
    ("12 EXAMPLE ST APT SMOKE", "12 Example St"),
    ("12 EXAMPLE ST FL BASEMENT", "12 Example St"),
    ("12 EXAMPLE ST RM FULL", "12 Example St"),
    ("12 EXAMPLE ST STE SMOKE", "12 Example St"),
    ("12 EXAMPLE ST #SMOKE", "12 Example St"),
    ("12 EXAMPLE ST : APT SMOKE", "12 Example St"),
    ("12 BURNING CAR ST", ""),
    ("2 CARS ON FIRE DR", ""),
    ("5 PEOPLE IN ST", ""),
    ("SMOKE ST & BURNING AVE", ""),
    # the rules' edges: a unit kind not taken, text on a side that is not the last, no house number
    ("12 EXAMPLE AVE LOT 5", ""),
    ("EXAMPLE AVE APT 3 & SAMPLE ST", ""),
    ("SAMPLE ST", ""),
    ("SMOKE ST", ""),
    ("CALLER STATES SMOKE COMING FROM EXAMPLE ST", ""),
    ("2 PEOPLE TRAPPED IN CAR", ""),
    ("", ""),
]
LEAK_WORDS = ("caller", "smoke", "barn", "reports", "says", "fell", "burning", "car", "cars", "fire", "outside",
              "showing", "neighbor", "basement", "trapped", "othertown", "home", "full", "people", "lot")


def test_alert_location_says_only_what_parsed():
    from sizeup.cad.sources import alert_location
    for loc, want in PARSED:
        got = alert_location(loc)
        assert got == want, (loc, got)
        assert not any(w in got.lower().split() for w in LEAK_WORDS), (loc, got)


def test_an_at_place_is_said_only_when_known_and_by_its_listed_name():
    """A place is looked up (the hub: common_place); only a known one is said, by its listed name, never the words
    the feed typed; at most PLACE_WORDS_MAX words are looked up at all."""
    from sizeup.cad.sources import PLACE_WORDS_MAX, alert_location
    asked = []

    def known(name):
        asked.append(name)
        return "Sample School" if name == "SAMPLE SCHOOL" else ""
    assert alert_location("@SAMPLE SCHOOL", place=known) == "@ Sample School"
    assert alert_location("@SAMPLE SCHOOL (12 EXAMPLE AVE)", place=known) == "12 Example Ave @ Sample School"
    assert alert_location("12 EXAMPLE AVE : @SAMPLE SCHOOL", place=known) == "12 Example Ave @ Sample School"
    assert alert_location("@SAMPLE SCHOOL CALLER SAYS SMOKE", place=known) == ""
    assert alert_location("12 EXAMPLE ST : @CALLER SAYS SMOKE", place=known) == "12 Example St"
    assert alert_location("PT FELL @ SAMPLE SCHOOL", place=known) == ""          # not where the county writes one
    anything = lambda name: name.title()
    six = " ".join(["SAMPLE"] * (PLACE_WORDS_MAX + 1))
    assert PLACE_WORDS_MAX == 5 and alert_location("@" + six, place=anything) == ""
    assert alert_location("@" + " ".join(["SAMPLE"] * PLACE_WORDS_MAX), place=anything) != ""
    boom = lambda name: 1 / 0
    assert alert_location("12 EXAMPLE AVE : @SAMPLE SCHOOL", place=boom) == "12 Example Ave"


def test_alert_location_a_known_town_and_a_known_street_only():
    from sizeup.cad.sources import alert_location, set_streets, set_towns
    try:
        set_towns(["Sample Village"])
        assert alert_location("12 EXAMPLE AVE SAMPLE VILLAGE APT 3") == "12 Example Ave, Apt 3, Sample Village"
        assert alert_location("12 EXAMPLE AVE, SAMPLE VILLAGE") == "12 Example Ave, Sample Village"
        assert alert_location("12 EXAMPLE AVE", town="SAMPLE VILLAGE") == "12 Example Ave, Sample Village"
        assert alert_location("12 EXAMPLE AVE", town="OTHERTOWN") == "12 Example Ave"     # not a known town
        assert alert_location("12 EXAMPLE AVE OTHERTOWN") == ""
        assert alert_location("12 EXAMPLE AVE SAMPLE VILLAGE NY") == "12 Example Ave, Sample Village"
        assert alert_location("12 SAMPLE LUTHER EXAMPLE JR BLVD") == "" and alert_location("12 SAMPLEWAY") == ""
        assert alert_location("EXAMPLE AVE & SAMPLE ST") == "Example Ave & Sample St"   # no street lists: suffixes
        set_streets({"sample village": ["Sample Luther Example Jr Blvd", "Sampleway"]})
        assert alert_location("12 SAMPLE LUTHER EXAMPLE JR BLVD") == "12 Sample Luther Example Jr Blvd"
        assert alert_location("12 SAMPLEWAY") == "12 Sampleway" and alert_location("SAMPLEWAY") == "Sampleway"
        assert alert_location("CALLER REPORTS SMOKE ON SAMPLEWAY") == ""
        assert alert_location("12 SAMPLEWAY CALLER REPORTS SMOKE") == ""
        assert alert_location("EXAMPLE AVE & SAMPLE ST") == ""     # street lists loaded: known streets only
        for loc in ("12 EXAMPLE AVE", "12 KIDS PLAYING RD", "12 SHOTS HEARD PL", "12 HE COLLAPSED ST", "12 DEAD BODY CT",
                    "12 SAMPLEWAY APT SMOKE KIDS"):
            assert alert_location(loc) == "", loc
        assert alert_location("12 SAMPLEWAY APT SMOKE") == "12 Sampleway"
        both = "SAMPLEWAY & SAMPLE LUTHER EXAMPLE JR BLVD"
        assert alert_location(both) == "Sampleway & Sample Luther Example Jr Blvd"
    finally:
        set_streets({})
        set_towns([])


def _pushed(tmp_path, location):
    rig = Rig(tmp_path)
    n = FakeNotifier()
    rig.cad.sources.on_new_feed = FeedPing(n, "", clock=lambda: rig.clock(), log=lambda m: None, schedule=Sched()).ping
    rig.feed.put("ZQ-9930", type="ALARM/COMM", location=location, times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    [m] = n.sent
    return rig, inc, m["body"]


def test_every_location_pushes_only_what_parsed_through_the_feed(tmp_path):
    for i, (loc, want) in enumerate(PARSED):
        _, inc, body = _pushed(tmp_path / str(i), loc)
        assert body == ("Alarm, Commercial" + (f", {want}" if want else "")), (loc, body)
        assert not any(w in body.lower().replace(",", " ").split() for w in LEAK_WORDS), (loc, body)
        assert inc["address_alert"] == want, (loc, inc["address_alert"])


def test_free_text_is_never_pushed_but_the_console_still_shows_it(tmp_path):
    rig, inc, body = _pushed(tmp_path, FREE)
    assert body == "Alarm, Commercial"
    assert inc["address_alert"] == "" and inc["address"].lower() == FREE.lower()      # shown as before
    [shown] = [i for i in rig.cad.state()["incidents"] if i["id"] == inc["id"]]
    assert shown["address"].lower() == FREE.lower() and shown["address_alert"] == ""


def test_a_common_place_pushes_its_own_address(tmp_path):
    """A feed's location that is a known place's name (common_place): its address and name as the incident has them."""
    rig = Rig(tmp_path)
    n = FakeNotifier()
    rig.cad.sources.on_new_feed = FeedPing(n, "", clock=lambda: rig.clock(), log=lambda m: None, schedule=Sched()).ping
    rig.cad.sources.common_place = lambda loc, data=None: (
        {"name": "SAMPLE SCHOOL", "label": "Sample School", "address": "40 EXAMPLE RD", "lat": None, "lon": None}
        if "SAMPLE SCHOOL" in loc else None)
    rig.feed.put("ZQ-9931", type="ALARM/COMM", location="@SAMPLE SCHOOL - CALLER SAYS SMOKE", times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    [m] = n.sent
    assert inc["address_alert"] == inc["address"]
    assert "40 Example Rd" in inc["address"] and "Sample School" in inc["address"]
    assert m["body"] == f"Alarm, Commercial, {inc['address']}" and "smoke" not in m["body"].lower()


def test_the_hub_says_a_known_place_by_its_listed_name(tmp_path):
    """Sources._alert looks a typed "@" place up in the department's names (common_place, local_places) and says the
    LISTED name, never the words the feed typed; a name nobody listed is not said."""
    rig = Rig(tmp_path)
    rig.cad.local_places = lambda: [{"key": "sample grade school", "name": "Sample Grade School", "aliases": ["SMPL SCH"],
                                     "address": "40 Example Rd", "lat": None, "lon": None}]
    src = rig.cad.sources
    assert src._alert("12 EXAMPLE AVE : @SMPL SCH", None) == "12 Example Ave @ Sample Grade School"
    assert src._alert("@SMPL SCH (12 EXAMPLE AVE)", None) == "12 Example Ave @ Sample Grade School"
    assert src._alert("12 EXAMPLE AVE : @CALLER SAYS SMOKE", None) == "12 Example Ave"
    n = FakeNotifier()
    src.on_new_feed = FeedPing(n, "", clock=lambda: rig.clock(), log=lambda m: None, schedule=Sched()).ping
    rig.feed.put("ZQ-9932", type="ALARM/COMM", location="12 EXAMPLE AVE : @SMPL SCH", times={"dispatched": T0})
    rig.poll()
    [inc] = rig.incidents()
    assert inc["address_alert"] == "12 Example Ave @ Sample Grade School"
    assert [m["body"] for m in n.sent] == ["Alarm, Commercial, 12 Example Ave @ Sample Grade School"]


def test_a_later_location_is_parsed_again_and_a_persons_address_clears_it(tmp_path):
    rig, inc, _ = _pushed(tmp_path, FREE)
    rig.at(30)
    rig.feed.change("ZQ-9930", location="12 EXAMPLE AVE")
    rig.poll()
    assert rig.incidents()[0]["address_alert"] == "12 Example Ave"
    rig.at(60)
    rig.feed.change("ZQ-9930", location="12 EXAMPLE ST CALLER REPORTS SMOKE")
    rig.poll()
    assert rig.incidents()[0]["address_alert"] == ""
    rig.at(90)
    rig.feed.change("ZQ-9930", location="14 EXAMPLE AVE")
    rig.poll()
    rig.cad.store.update_incident(inc["id"], {"address": "16 Example Ave"}, operator="tester")
    assert rig.cad.store.incident(inc["id"])["address_alert"] == ""


GAZETTEER = Path(__file__).resolve().parents[1] / "data" / "gazetteer.sqlite"


@pytest.mark.skipif(not GAZETTEER.is_file(), reason="no gazetteer data")
def test_every_gazetteer_street_with_a_number_is_said():
    """No false negatives on real streets: with the street lists loaded (as the hub runs), "12 <street>" is said for
    every gazetteer street (hyphenated names, "The Avenue", highways' names included)."""
    from sizeup.cad.sources import alert_location, set_streets
    from sizeup.geo.gazetteer import Gazetteer
    by = Gazetteer(GAZETTEER).streets_by_town()
    names = sorted({n for v in by.values() for n in v})
    try:
        set_streets(by)
        bad = [n for n in names if not alert_location(f"12 {n.upper()}")]
    finally:
        set_streets({})
    assert len(names) > 1000 and bad == []
