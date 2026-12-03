"""HPN ATC as intel (#1070): data/intel/airport.json, sizeup/intel/airport.py, the switch [atc] prealerts / Settings >
System > Intel's airport_prealerts.

Admin: "Airport prealerts should come in as intel, just like PD and others do ... They should feel the same that those
do in how we handle those prealerts today for PD/etc." What is held here:
  - the pack: scope air:* only; every data/atc/rules.json rule family raises its category; a bare word (fire, crash,
    emergency) is map only, never a push alone (a misheard word in a routine clearance); the model's cues cover every
    wording of each category's rules;
  - the switch: "legacy" (the default) keeps the pack at log and sizeup/atc.py pushes as before; "intel" lets the pack
    push on the intel topic and the old watch raises its 60 Control pre-alert unpushed; turned at runtime both ways;
  - the aircraft: the callsign heard matched to the Aircraft layer, on the push's third line, the Intel page's row,
    the console's card; its place when none was heard (the aircraft's fix, else the airport); a heard place first;
  - ADS-B: a fast drop adds evidence to the words; flying on normally after them lowers an accident's;
  - the PD feedback loop on an airport event: votes, notes with tags, the review queue, the export.

Invented aircraft and words only (N123SA, "Sample 45"); no real callsign, tail, transcript or time."""

from __future__ import annotations

import csv
import io
import itertools
import json

import pytest

from sizeup.cad.api import CadApi
from sizeup.cloud.access import Identity
from sizeup.intel import airport as air
from sizeup.intel import backing as B
from sizeup.intel import rules as rules_mod
from sizeup.intel.engine import IntelEngine, RecordingSink
from sizeup.intel.events import MemoryEvents
from sizeup.intel.model import AIR_AT_AIRCRAFT, AIR_AT_AIRPORT
from tests.test_intel import Clock
from tests.test_intel_page import T0, listing, site  # noqa: F401
from tests.test_roles import CASEY, JORDAN, VAL, call

SRC = "air:HPN Tower"
CALL = "November one two three Sierra Alpha"          # N123SA, invented


def plane(**kw):
    p = {"hex": "abc123", "flight": "N123SA", "reg": "N123SA", "type": "C172", "lat": 41.09, "lon": -73.73,
         "alt": 1400, "gs": 90, "vr": 0, "dist": 1.6, "phase": "arriving", "rwy": "16", "pos_at": T0}
    p.update(kw)
    return p


def arow(tid, text, at, **kw):
    r = {"id": tid, "start": at, "end": at + 3, "source": SRC, "channel": "HPN Tower", "system": "airband",
         "service": "air", "dept": "", "tier": "", "talkgroup": None, "talker": "", "rig": "", "radio_id": "",
         "text": text, "alt_text": "", "model": "whisper", "status": "done"}
    r.update(kw)
    return r


def airport_packs(settings=None):
    return [p for p in rules_mod.load_packs(None, settings or {}) if p.name == "airport"]


def engine(mode="intel", planes=(), clock=None):
    clock = clock or Clock(T0)
    sink = RecordingSink()
    e = IntelEngine(settings={"intel": {"airport_prealerts": mode}}, events=MemoryEvents(), sink=sink, thread=False,
                    clock=clock, packs=airport_packs())
    e.airport = air.AirportContext(aircraft=lambda: list(planes), clock=clock)
    return e, sink, clock


def feed(e, clock, texts, gap=8.0):
    out = []
    for text in texts:
        clock.t += gap
        out += e.feed(arow(f"a{int(clock.t * 10)}", text, clock.t - 4))
    return out


def pushed(sink):
    return [(ev.category, d.message) for ev, d in sink.pushes if d.would_push]


# -- the pack ------------------------------------------------------------------------------------------------------------

def test_the_pack_reads_the_airband_sources_only():
    [p] = airport_packs()
    assert p.src.get("airport") is True and p.mode == "push" and p.threshold == 0.6
    assert p.in_scope({"source": SRC, "service": "air"}) and p.in_scope({"source": "air:HPN Ground", "service": "other"})
    for key, svc in (("fm:FG1", "fire"), ("p25:westchester:307", "fire"), ("p25:mrrs:9211", "police")):
        assert not p.in_scope({"source": key, "service": svc})


@pytest.mark.parametrize("text, cat", [
    ("Mayday mayday mayday, Sample 45, engine failure", "emergency"),
    ("Sample 45 is declaring an emergency", "emergency"),
    ("pan pan pan pan, Sample 45, we have smoke in the cockpit", "fire"),
    ("tower, there's a brush fire off the departure end of runway one six", "fire"),
    ("roll the trucks, emergency aircraft on final", "emergency"),
    ("we've got a fire on the ramp by the hangars", "fire"),
    ("Sample 45, how many souls on board", "emergency"),
    ("the aircraft crashed short of the runway", "accident"),
    ("Sample 45 has a disabled aircraft on the runway", "runway"),
    ("unsafe gear indication, we'd like a low pass", "gear"),
    ("we have a fuel leak", "fuel"),
    ("passenger is unresponsive, request an ambulance", "medical"),
    ("we had a bird strike on departure", "bird"),
    ("we were just lasered off the right side", "laser"),
])
def test_each_rule_family_raises_its_category_and_pushes(text, cat):
    e, sink, clock = engine()
    evs = feed(e, clock, [text])
    assert cat in {ev.category for ev in evs}
    assert any(c == cat or c == "emergency" for c, _m in pushed(sink))


@pytest.mark.parametrize("text", [
    "Sample 45, cleared to land runway three four, number two, we have a fire",    # a misheard word in a clearance
    "Crash.",                                                                       # one garbled word
    "looks like an accident on the highway below us",
])
def test_a_bare_word_is_map_only_never_a_push(text):
    e, sink, clock = engine()
    evs = feed(e, clock, [text])
    assert evs and all(ev.mode == "map" for ev in evs)
    assert pushed(sink) == []


@pytest.mark.parametrize("text", [
    "Sample 45, contact departure, have a good night",
    "no smoking in the lav please",
    "the ILS went down this morning, it's back",
    "we are not declaring an emergency",
    "fire up the APU when ready",
    "Sample 45, any emergency, say intentions",                                     # a weak word alone: under it
    "lost contact with the traffic, how are we doing",
])
def test_routine_and_negated_words_raise_nothing_that_pushes(text):
    e, sink, clock = engine()
    feed(e, clock, [text])
    assert pushed(sink) == []


def test_an_unclear_transmission_is_never_read():
    """A transcript speech-to-text judged unclear (sizeup/stt_quality.py) has no words for the rules: no event."""
    e, sink, clock = engine()
    clock.t += 10
    assert e.feed(arow("u1", "mayday mayday mayday", clock.t - 4, status="unclear")) == []
    assert pushed(sink) == []


def test_a_bare_word_beside_a_strong_rule_pushes_with_it():
    e, sink, clock = engine()
    feed(e, clock, ["we see a fire, smoke off the end", "roll the trucks, brush fire off the departure end of runway 16"])
    assert [c for c, _m in pushed(sink)] == ["fire"]


def test_one_call_one_pre_alert_the_emergency_takes_the_rest():
    e, sink, clock = engine(planes=[plane()])
    feed(e, clock, [f"tower, {CALL}, engine failure, we need to land", "mayday mayday", "roll the trucks"])
    opened = [ev for ev in e.events.all() if ev.status == "open"]
    assert [ev.category for ev in opened] == ["emergency"]
    assert len(pushed(sink)) == 1


# -- the switch ------------------------------------------------------------------------------------------------------------

def test_legacy_keeps_the_pack_at_log_and_intel_lets_it_push_at_runtime():
    e, sink, clock = engine(mode="legacy")
    assert e.airport_mode() == "legacy" and [p.mode for p in e.packs] == ["log"]
    feed(e, clock, ["mayday mayday mayday"])
    assert pushed(sink) == [] and [ev.mode for ev in e.events.all()] == ["log"]
    e._settings_src = {"intel": {"airport_prealerts": "intel"}}
    e.reload()
    assert e.airport_mode() == "intel" and [p.mode for p in e.packs] == ["push"]
    clock.t += 3600
    feed(e, clock, ["Sample 45 is declaring an emergency"])
    assert [c for c, _m in pushed(sink)] == ["emergency"]
    e._settings_src = {"intel": {}}                    # back to the config's ([atc] prealerts, legacy by default)
    e.reload()
    assert e.airport_mode() == "legacy" and [p.mode for p in e.packs] == ["log"]
    e.airport_default = "intel"
    e.reload()
    assert e.airport_mode() == "intel"


def test_the_switch_never_reaches_another_pack():
    packs = rules_mod.load_packs()
    e = IntelEngine(settings={"intel": {"airport_prealerts": "legacy"}}, events=MemoryEvents(), sink=RecordingSink(),
                    thread=False, clock=Clock(T0))
    assert {p.name: p.mode for p in e.packs} == {**{p.name: p.mode for p in packs}, "airport": "log"}


class Alerts:
    def __init__(self):
        self.raised = []

    def raise_alert(self, a):
        self.raised.append(a)
        return {"id": len(self.raised)}, True


@pytest.mark.parametrize("mode, push", [("legacy", True), ("intel", False)])
def test_the_old_watch_raises_its_60_control_pre_alert_and_pushes_only_in_legacy(mode, push):
    from sizeup.atc import AtcWatch
    alerts = Alerts()
    clock = Clock(T0)
    w = AtcWatch(alerts, ["HPN Tower"], clock=clock, log=lambda m: None, prealerts=lambda: mode)
    w.heard({"id": "x1", "source": "HPN Tower", "start": T0 - 5, "end": T0 - 2, "text": "mayday mayday, Sample 45"})
    [a] = alerts.raised
    assert a.push is push and a.source == "atc"


def test_config_and_settings_take_only_legacy_or_intel(tmp_path):
    from sizeup.cad.store import CadError
    from sizeup.config import ConfigError, _atc
    from sizeup.intel.admin import clean_value
    assert _atc({}, tmp_path)["atc_prealerts"] == "legacy"
    assert _atc({"atc": {"prealerts": "intel"}}, tmp_path)["atc_prealerts"] == "intel"
    with pytest.raises(ConfigError):
        _atc({"atc": {"prealerts": "both"}}, tmp_path)
    assert clean_value("airport_prealerts", "intel", {}) == "intel" and clean_value("airport_prealerts", "", {}) == ""
    with pytest.raises(CadError):
        clean_value("airport_prealerts", "on", {})


# -- the aircraft and the place -----------------------------------------------------------------------------------------

def test_the_aircraft_is_on_the_event_and_the_push_third_line():
    e, sink, clock = engine(planes=[plane()])
    [ev] = feed(e, clock, [f"tower, {CALL}, mayday mayday, engine failure"])
    assert ev.aircraft["callsign"] == "N123SA" and ev.aircraft["type"] == "C172" and ev.aircraft["match"] >= 0.7
    [(_cat, msg)] = pushed(sink)
    assert msg["title"] == "HPN · Aircraft emergency" and "airplane" in msg["tags"]
    where, when, acl = msg["body"].split("\n")
    assert where.endswith("of HPN") and " NM " in where                            # the aircraft's fix, no place heard
    assert when.endswith("high")
    assert acl.startswith("N123SA (C172)") and "1,400 ft" in acl and "arriving 16" in acl and "ADS-B match" in acl
    assert ev.basis == AIR_AT_AIRCRAFT and "(unconfirmed)" not in where


def test_no_aircraft_on_adsb_is_said_so_and_the_airport_is_the_place():
    e, sink, clock = engine(planes=[])
    [ev] = feed(e, clock, [f"tower, {CALL}, mayday mayday"])
    assert ev.aircraft["callsign"] and ev.aircraft.get("hex") is None
    [(_c, msg)] = pushed(sink)
    assert msg["body"].split("\n")[0] == air.AIRPORT_LABEL and "heard, not on ADS-B" in msg["body"]
    assert ev.basis == AIR_AT_AIRPORT


def test_a_heard_place_is_the_place_and_the_fallback_never_splits_a_call():
    e, sink, clock = engine(planes=[plane()])
    evs = feed(e, clock, [f"tower, {CALL}, brush fire off the departure end of runway one six",
                          "copy, smoke and flames, we see it too"])
    fires = {ev.id for ev in evs if ev.category == "fire"}
    assert len(fires) == 1
    ev = e.events.get(fires.pop())
    assert ev.precision == "landmark" and ev.lat is not None and not ev.confirmed and "runway 16" in ev.label_full
    assert "departure end of runway 16" in ev.basis
    [(_c, msg)] = pushed(sink)
    assert msg["body"].split("\n")[0].endswith("(unconfirmed)")


def test_adsb_a_fast_drop_adds_to_the_words_and_flying_on_lowers_them():
    dropping = plane(alt=900, vr=-3500, pos_at=T0)
    e, sink, clock = engine(planes=[dropping])
    feed(e, clock, [f"{CALL}, lost radar contact"])
    [ev] = [x for x in e.events.all() if x.category == "accident"]
    assert any(r[0] == "air.adsb_worse" for r in ev.rules) and ev.what_score > 0.7
    assert [c for c, _m in pushed(sink)] == ["accident"]
    e, sink, clock = engine(planes=[dropping])
    feed(e, clock, [f"{CALL}, contact departure"])                      # a drop with no accident words: nothing
    assert e.events.all() == []
    # flying on normally after the words: a weak accident rule counts at atc.ADSB_NORMAL of its weight (as the old
    # watch does); one that alerts alone stays at the threshold
    flying = plane(alt=3000, vr=0, gs=120, pos_at=T0 + 600)
    e, sink, clock = engine(planes=[flying])
    def weights(e):
        return {r[0]: r[2] for ev in e.events.all() for r in ev.rules}
    feed(e, clock, [f"{CALL}, lost radar contact, we lost contact with him"])
    assert weights(e) == {"air.lost_radar": 0.6, "air.lost_contact": 0.135}
    e, sink, clock = engine(planes=[])
    feed(e, clock, [f"{CALL}, lost radar contact, we lost contact with him"])
    assert weights(e) == {"air.lost_radar": 0.6, "air.lost_contact": 0.45}


# -- the model's cues -----------------------------------------------------------------------------------------------------

def test_every_wording_of_a_categorys_rules_says_one_of_its_cues():
    raw = json.loads((rules_mod.DATA / "airport.json").read_text())
    [pack] = airport_packs()
    m = B.ModelBacking(dict, clock=Clock(0), log=lambda t: None, backend=B.FakeBackend(None))
    checked, missing = 0, []
    for r in raw["rules"]:
        for src in r.get("any") or []:
            items = [i for i in rules_mod._items(src) if i != rules_mod.GAP]
            for combo in itertools.islice(itertools.product(*items), 2000):
                text = " ".join(w for alt in combo for w in alt)
                checked += 1
                if not m._cued(pack, r["category"], text, []):
                    missing.append((r["id"], text))
    assert checked > 300 and missing == []
    assert all(c["model_cues"] and c["describe"] for c in raw["categories"].values())


# -- the PD feedback loop on an airport event ----------------------------------------------------------------------------

def airband(cad, tid, text, at):
    cad.comms.record({"id": tid, "start": at, "end": at + 3, "source": "HPN Tower", "source_key": SRC,
                      "system": "airband", "group": "Airband", "service": "air", "unit": "", "text": text,
                      "status": "done", "model": "whisper"})
    cad.intel.consider(tid)
    cad.intel.drain()


def test_an_airport_event_has_the_pd_rows_votes_notes_review_and_export(site):  # noqa: F811
    cad, clock = site
    cad.intel.airport = air.AirportContext(aircraft=lambda: [plane()], clock=clock)
    cad.settings._commit([("intel", "airport_prealerts", "intel")], "test", [("system", "intel/test", None, "test")])
    cad.intel.reload()
    airband(cad, "h1-t0", f"tower, {CALL}, mayday mayday, engine failure", T0)
    [e] = [x for x in cad.intel.events.open_events() if x.pack == "airport"]
    assert e.pushed_at is not None
    api = CadApi(cad)
    [row] = [r for r in listing(cad)["events"] if r["id"] == e.id]
    assert row["pack_label"] == "HPN" and row["label"] == "Aircraft emergency" and row["level"] == "push"
    assert row["aircraft"]["callsign"] == "N123SA" and row["aircraft_line"].startswith("N123SA (C172)")
    assert row["place"].endswith("of HPN") and row["lat"] is not None
    card = cad.intel_admin.shown(next(r for r in cad.intel.events.rows("id = ?", (e.id,), 1)))
    assert card["aircraft"]["callsign"] == "N123SA" and card["aircraft_line"]
    # votes, as PD's
    assert call(api, f"/api/cad/intel/{e.id}/feedback", {"verdict": "useful"}, VAL)[0] == 200
    assert call(api, f"/api/cad/intel/{e.id}/feedback", {"verdict": "should_push"}, JORDAN)[0] == 200
    # a note with tags, a corrected category and place, in the review queue until done
    code, out = call(api, f"/api/cad/intel/{e.id}/notes", {"text": "an engine problem, not a mayday",
                                                           "tags": ["rule_to_add"], "corrected_category": "engine",
                                                           "corrected_place": "Sample Rd at Test Ave"}, VAL)
    assert code == 200, out
    assert [r["id"] for r in listing(cad, review=1)["events"]] == [e.id]
    fb = {r["verdict"] for r in cad.store.q("SELECT verdict FROM intel_feedback WHERE event_id = ?", (e.id,))}
    assert {"useful", "should_push", "rule_to_add"} <= fb
    # the admin's export: the same file as PD's, the airport event in it
    code, raw, *_ = api.get("/api/cad/intel/export.csv", "", Identity(email=CASEY))
    assert code == 200
    [x] = [r for r in csv.DictReader(io.StringIO(raw.decode())) if r["category"] == "emergency"]
    assert "rule_to_add" in x["notes"] and "air.mayday" in x["hits"]


# -- the multi-transmission story (sizeup/airport_watch.py, PR 2) -----------------------------------------------------

@pytest.mark.parametrize("mode", ["legacy", "intel"])
def test_the_go_around_story_is_an_airport_pack_event_in_intel_mode_only(mode):
    """A go-around and a flap problem over two transmissions (no single rule says it): legacy, the watch pushes its own
    pre-alert as before; intel, its pre-alert is raised unpushed (the 60 Control column) and the airport pack pushes
    the story, on its last transmission, with the aircraft the watch followed."""
    from sizeup.atc_normalize import normalize
    from tests.test_airport_watch import NIGHT, World
    w = World()
    e, sink, _clock = engine(mode=mode, planes=w.planes, clock=w.clock)
    rows = {}

    def heard(s, text):
        w.n += 1
        tid = f"tx{w.n}"
        t = w.at(s)
        rows[tid] = arow(tid, normalize(text), t - 3)
        e.feed(rows[tid])
        return w.w.heard_atc({"id": tid, "source": "HPN Tower", "start": t - 3, "end": t, "text": normalize(text)})

    w.w.prealerts = e.airport_mode
    w.w.to_intel = lambda tid, ac: e.detected(tid, "air.abnormal", ac, row=rows[tid])
    heard(0, "November one two three alpha bravo, RNAV yankee three four, cleared to land")
    a = heard(60, "November one two three alpha bravo is going around, we have a flat problem")
    assert a is not None and a["kind"] == "abnormal" and w.clock.t == NIGHT + 60     # the watch's own, as before
    if mode == "legacy":
        assert len(w.push.sent) == 1 and pushed(sink) == []
        return
    assert w.push.sent == [] and a["status"] == "open"                  # raised, unpushed: the pack pushes instead
    [(cat, msg)] = pushed(sink)
    [ev] = [x for x in e.events.all() if x.category == "emergency"]
    assert cat == "emergency" and any(r[0] == "air.abnormal" for r in ev.rules) and ev.traffic_ids == ["tx2"]
    assert ev.aircraft["callsign"] == "N123AB" and ev.aircraft["hex"] == "a0b1c2"
    assert msg["body"].split("\n")[2].startswith("N123AB (C68A)")
    # the watch escalating it later is no second push from either path
    heard(100, "yeah we just had a flat fail indication, we have to run a checklist, we may go to a different airport")
    assert w.push.sent == [] and len(pushed(sink)) == 1


def test_a_detection_is_a_rule_settings_turn_off():
    e, sink, clock = engine()
    clock.t += 10
    row = arow("d1", "say again", clock.t - 4)
    e.feed(row)
    e._fixed_packs = airport_packs({"intel_rules": {"air.abnormal": {"enabled": False}}})
    e.reload()
    assert e.detected("d1", "air.abnormal", {"callsign": "N123SA"}, row=row) == [] and pushed(sink) == []
