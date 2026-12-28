"""60 Control's words under a rig's radio ID (#1484, sizeup/cad/consolevoice.py): the rig keys up over the console, so
the clip is named for the rig. Judged narrowly, from the row's current text, and no status comes from such a row.
Invented units (E91-E94, chief 9901) and words."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from sizeup.cad.consolevoice import judge
from sizeup.cad.statushints import Phrases
from sizeup.tz import TZ
from tests.test_radios import Clock, _event_with, cad, tx, uid
from tests.test_reminders_ui import browser  # noqa: F401  (the fixture)
from tests.test_settings_no_redraw import Site

ROOT = Path(__file__).parent.parent
P = Phrases({"E91": "Engine 91", "E92": "Engine 92", "E93": "Engine 93", "E94": "Engine 94", "TL2": "Tower Ladder 2",
             "9901": "99 01"}, kinds={"9901": "chief"})
NOON = datetime(2026, 12, 1, 12, 0, tzinfo=TZ).timestamp()
ASK = "Engine 9293 94 receive."


@pytest.mark.parametrize("text,case", [
    (ASK, "console"),
    ("Engine 92, Engine 93, do you copy?", "console"),
    ("60 Control to Engine 92 and 93, did you receive?", "console"),
    ("9293 received?", "console"),
    ("Engine 91, 92, 93 copy", "console"),                     # itself and two others
    ("Engine 92 receive", "unsure"),
    ("Engine 91 92, copy?", "unsure"),
    ("9901, do you copy?", "unsure"),
    ("Engine 91 received.", ""),                               # itself
    ("Engine 91 receive?", ""),
    ("Message received", ""),
    ("Received.", ""),
    ("Engine 92, Engine 93 received.", ""),                    # no question: an acknowledgement
    ("Engine 92 and 93 on location, do you copy?", ""),        # anything besides the ask
    ("Engine 92 93, time 1152, copy", ""),
    ("1202 copy", ""),
    ("Engine 9295 receive", ""),                               # doesn't split into the board's numbers
    ("Receive Engine 92 93", ""),
    ("", ""),
])
def test_only_a_whole_ask_to_other_units(text, case):
    assert judge(text, "E91", P, NOON) == case


def test_a_time_read_back_is_not_two_units_and_a_chief_is_always_the_chief():
    q = Phrases({"E12": "Engine 12", "E13": "Engine 13", "E91": "Engine 91"})
    assert judge("1213 copy", "E91", q, NOON + 13 * 60) == ""          # 12:13 now
    assert judge("1213 copy", "E91", q, NOON + 3600 * 5) == "console"
    assert judge(ASK, "9901", P, NOON) == ""
    assert judge(ASK, "", P, NOON) == judge(ASK, "E91, E92", P, NOON) == ""


# -- through the CAD -------------------------------------------------------------------------------------------

def setup(tmp_path):
    d = json.loads((ROOT / "data" / "cad_lists.json").read_text())
    d["units"].update({f"E{n}": {"kind": "engine", "spoken": f"Engine {n}"} for n in range(91, 95)})
    d["unit_boards"][0]["units"] += [f"E{n}" for n in range(91, 95)]
    (tmp_path / "lists.json").write_text(json.dumps(d))
    clock = Clock()
    c = cad(tmp_path, clock, lists=str(tmp_path / "lists.json"))
    inc = _event_with(c, ["E91"], clock)
    clock.t += 30
    return c, clock, inc


def turn(c, clock, k, text, rig="", unit="", radio_id="7000001", call="307-1-call_1", tg=307, **kw):
    return dict(tx(f"{call}-t{k}", clock.t + k, "Fire/EMS 15", rig=rig, unit=unit or rig, tg=tg, text=text,
                   radio_id=radio_id), **kw)


def console(c, clock, text="Units back in service", k=0, **kw):
    return turn(c, clock, k, text, unit="60 Ctrl OP 3", radio_id="600003", **kw)


def row(c, k, call="307-1-call_1"):
    return c.store.one("SELECT * FROM radio_traffic WHERE id = ?", (f"{call}-t{k}",))


def shape(c, k):
    r = row(c, k)
    return r["talker"], r["rig"], r["dispatcher"], r["voice"], r["id_says"], r["radio_id"]


def links(c, k):
    return [(x["incident_id"], x["why"], x["unit"]) for x in
            c.store.q("SELECT * FROM radio_links WHERE traffic_id = ?", (f"307-1-call_1-t{k}",))]


def hints(c):
    return [(h["unit"], h["status"]) for h in c.state()["status_hints"]]


CONSOLE = ("60 Ctrl OP 3", "", 1, "console", "E91", "7000001")
RIGS_OWN = ("E91", "E91", 0, "", "", "7000001")


def test_the_console_still_talking_as_the_rig_keys_up(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(console(c, clock))
    assert c.record_traffic(turn(c, clock, 1, ASK, rig="E91")) == [inc["id"]]
    assert shape(c, 1) == CONSOLE
    assert links(c, 1) == [(inc["id"], "dispatcher", "E91")]
    assert links(c, 0) == [(inc["id"], "dispatcher", "E91")]          # the turn before: on it as ever
    assert hints(c) == []
    c.record_traffic(turn(c, clock, 1, ASK, rig="E91"))               # sent again: the same
    assert shape(c, 1) == CONSOLE and links(c, 1) == [(inc["id"], "dispatcher", "E91")]
    got = next(r for r in c.comms_query({})["rows"] if r["id"].endswith("-t1"))
    assert (got["voice"], got["id_says"], got["talker"]) == ("console", "E91", "60 Ctrl OP 3")
    # the rig's next clip counts as before
    c.record_traffic(turn(c, clock, 2, "Engine 91 on location", rig="E91"))
    assert shape(c, 2) == RIGS_OWN and links(c, 2) == [(inc["id"], "unit", "E91")]
    assert hints(c) == [("E91", "OL")]


def test_talker_unsure_and_no_talker_claimed(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(console(c, clock))
    c.record_traffic(turn(c, clock, 1, "Engine 92, do you copy?", rig="E91"))
    assert shape(c, 1) == ("", "", 0, "unsure", "E91", "7000001")
    assert links(c, 1) == [(inc["id"], "dispatcher", "E91")] and hints(c) == []


def test_a_rig_answering_the_console_gives_its_status_as_today(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(console(c, clock, "Engine 91, are you responding?"))
    c.record_traffic(turn(c, clock, 1, "Responding.", rig="E91"))
    assert shape(c, 1) == RIGS_OWN and links(c, 1) == [(inc["id"], "unit", "E91")]
    assert hints(c) == [("E91", "RS")]


@pytest.mark.parametrize("voice", ["", "console", "unsure"])
def test_a_marked_row_never_makes_a_status_whatever_its_words(tmp_path, voice):
    """The mark alone decides (consider): also for words the rule would never mark, e.g. a wording added later."""
    c, clock, _inc = setup(tmp_path)
    c.record_traffic(console(c, clock))
    c.record_traffic(turn(c, clock, 1, "Go ahead", rig="E91"))
    assert hints(c) == []
    with c.store.tx() as db:
        db.execute("UPDATE radio_traffic SET text = 'Engine 91 on location', voice = ? WHERE id = ?", (voice, row(c, 1)["id"]))
    c.hints.consider(row(c, 1)["id"])
    assert hints(c) == ([] if voice else [("E91", "OL")])


@pytest.mark.parametrize("change", ["opens the call", "not after the console", "emergency", "another talkgroup"])
def test_the_rig_is_believed_otherwise(tmp_path, change):
    c, clock, _inc = setup(tmp_path)
    if change == "opens the call":
        k = 0
    else:
        k = 1
        tg = {"tg": 309} if change == "another talkgroup" else {}
        c.record_traffic(turn(c, clock, 0, "Go ahead", rig="E92", radio_id="7000002", **tg)
                         if change == "not after the console" else console(c, clock, **tg))
    kw = {"emergency": True} if change == "emergency" else {"tg": 309} if change == "another talkgroup" else {}
    c.record_traffic(turn(c, clock, k, ASK, rig="E91", **kw))
    assert shape(c, k) == RIGS_OWN


def test_decided_from_the_current_text_and_undone_by_a_better_one(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(console(c, clock))
    c.record_traffic(dict(turn(c, clock, 1, "", rig="E91"), status="pending"))     # the hub transcribes it
    tid = "307-1-call_1-t1"
    c.comms.retext(tid, ASK, "done")
    assert shape(c, 1) == CONSOLE and links(c, 1) == [(inc["id"], "dispatcher", "E91")] and hints(c) == []
    c.comms.set_alt(tid, {"text": "Engine 91 responding", "model": "other"})      # the other engine's never decides
    assert shape(c, 1) == CONSOLE
    c.comms.retext(tid, "Engine 91 on location", "done")                          # a re-run
    assert shape(c, 1) == RIGS_OWN and links(c, 1) == [(inc["id"], "unit", "E91")] and hints(c) == [("E91", "OL")]
    c.comms.retext(tid, ASK, "done")                                              # and back: its suggestion withdrawn
    assert shape(c, 1) == CONSOLE and hints(c) == []


def test_the_console_row_logged_second_and_a_radio_named_later(tmp_path):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(turn(c, clock, 1, ASK, rig="E91"))
    assert shape(c, 1) == RIGS_OWN
    c.record_traffic(console(c, clock))
    assert shape(c, 1) == CONSOLE and links(c, 1) == [(inc["id"], "dispatcher", "E91")]
    c.comms.relink("p25", "7000001", "E92")                                       # never its rig back
    assert shape(c, 1) == CONSOLE
    c.comms.rerig("p25", "7000001", "E91", "E94", "Lt. Ruiz")                     # the radio was on another rig
    assert shape(c, 1) == ("60 Ctrl OP 3", "", 1, "console", "E94", "7000001")


@pytest.mark.parametrize("named", [True, False], ids=["radio in the registry", "radio unknown"])
@pytest.mark.parametrize("words,emergency", [("mayday mayday", False), ("", True), ("mayday", True)])
def test_other_evidence_on_a_marked_clip_alarms_the_rig_as_ever(tmp_path, named, words, emergency):
    def alarm(judged: bool):
        d = tmp_path / str(judged)
        d.mkdir()
        c, clock, _inc = setup(d)
        if not judged:
            c.comms.voice_units = None                  # as before the rule
        if named:
            c.radios.save({"system": "p25", "radio_id": "7000001", "unit": "E91", "operator": "Lt. Ruiz"})
        c.record_traffic(console(c, clock))
        c.record_traffic(turn(c, clock, 1, ASK, rig="E91"))
        assert row(c, 1)["voice"] == ("console" if judged else "")
        a = c.alarms.on_traffic(turn(c, clock, 1, words, rig="E91", emergency=emergency))   # as the monitor holds it
        got = c.alarms.push_decision(a)
        return ({k: a[k] for k in ("rig", "unit", "level", "emergency", "keywords", "incident_id", "pushed")},
                got.push, got.reason, got.incident_id)

    marked, plain = alarm(True), alarm(False)
    assert marked == plain and marked[0]["rig"] == "E91" and marked[1]


def beside(c, clock, inc, k):
    """Another unit's turn right after a marked row: taken for 60 Control's, it links that row to the unit's call."""
    other = c.create({"type": "STRU", "address": "1 Main St", "operator": "Lt. Ruiz"})
    c.dispatch(other["id"], {"unit_ids": [uid(c, "E92")], "operator": "Lt. Ruiz"})
    clock.t += 1
    c.record_traffic(turn(c, clock, k, "Engine 92 on location", rig="E92", radio_id="7000002"))
    return other["id"]


@pytest.mark.parametrize("how", ["retext", "sent again", "kept"])
def test_given_back_to_its_rig_it_loses_the_links_only_the_mark_made(tmp_path, how):
    c, clock, inc = setup(tmp_path)
    c.record_traffic(console(c, clock))
    c.record_traffic(turn(c, clock, 1, ASK, rig="E91"))
    other = beside(c, clock, inc, 2)
    tid = "307-1-call_1-t1"
    assert (other, "dispatcher", "E92") in links(c, 1)
    if how == "kept":
        c.radiolog.keep(tid, other, "Lt. Ruiz")
    if how == "sent again":
        c.record_traffic(turn(c, clock, 1, "Engine 91 on location", rig="E91"))
    else:
        c.comms.retext(tid, "Engine 91 on location", "done")
    assert shape(c, 1) == RIGS_OWN
    want = [(inc["id"], "unit", "E91")] + ([(other, "dispatcher", "E92")] if how == "kept" else [])
    assert sorted(links(c, 1)) == sorted(want)


def test_a_row_that_cannot_match_is_never_judged(tmp_path, monkeypatch):
    c, clock, _inc = setup(tmp_path)
    c.record_traffic(console(c, clock))
    monkeypatch.setattr(c.comms, "_voice_apply", lambda *a: pytest.fail("read for a row that cannot match"))
    c.record_traffic(turn(c, clock, 1, "Engine 91 on location", rig="E91"))
    c.comms.retext("307-1-call_1-t1", "Responding.", "done")
    c.record_traffic(turn(c, clock, 2, ASK, rig="E91", tg=309))


def test_the_radio_page_shows_who_is_talking_and_the_id_on_hover(tmp_path, monkeypatch, browser):  # noqa: F811
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    s = Site(tmp_path, monkeypatch)
    try:
        s.cad.comms.voice_units = lambda: P
        now = s.cad.comms.clock()
        for k, text in enumerate(["Units back in service", ASK, "Engine 92 receive"]):
            if k == 2:                                   # another call: unsure
                s.cad.record_traffic(tx("307-1-call_2-t0", now - 20, "Fire/EMS 15", unit="60 Ctrl OP 3", tg=307,
                                        radio_id="600003", text="Go ahead"))
            call, n = ("call_2", 1) if k == 2 else ("call_1", k)
            s.cad.record_traffic(tx(f"307-1-{call}-t{n}", now - 30 + k * 8, "Fire/EMS 15", tg=307, text=text,
                                    rig="E91" if k else "", unit="E91" if k else "60 Ctrl OP 3",
                                    radio_id="7000001" if k else "600003"))
        pg = browser.new_page()
        pg.set_default_timeout(15000)
        pg.route(lambda url: not url.startswith(s.base), lambda route: route.abort())
        pg.goto(s.base + "/cad#radio")
        pg.wait_for_selector(".rigtag[title='ID says E91']")
        got = pg.eval_on_selector_all(".rigtag[title='ID says E91']", "els => els.map((e) => e.textContent)")
        assert set(got) == {"60 Control", "talker unsure"}
        pg.close()
    finally:
        s.ws.shutdown()
