"""A county key-up trunk-recorder sends with a radio ID and no talker alias gets the alias already known for that radio:
at the source (the live log's, else Settings > Radios > Radio IDs' stored one), in Comms.record for a station that didn't
know it, and on read for rows already stored bare. Never another P25 system's.

Every radio ID, alias and label here is invented (99003xx); no real one is in this file."""

from __future__ import annotations

import time
from dataclasses import replace

from sizeup.app import App
from sizeup.cloud.hub import HubApp
from sizeup.radio.live import LiveTalk
from sizeup.radio.p25 import CallIngest
from tests.test_app import cfg, wait
from tests.test_cloud import hub_cfg
from tests.test_p25 import LABELS, day_dir, settled, tr_call
from tests.test_radios import cad

DISP, OTHER, NOBODY = "9900301", "9900302", "9900303"
NAME, NAME2 = "60 Ctrl OP 99", "60 Ctrl OP 98"


def row(c, tid, unit, radio_id, **kw):
    c.record_traffic({"id": tid, "start": time.time(), "end": time.time() + 2, "source": "Fire/EMS 15", "talkgroup": 307,
                      "unit": unit, "radio_id": radio_id, "rig": "", "text": "words", "status": "done", **kw})
    return c.store.one("SELECT talker, dispatcher FROM radio_traffic WHERE id = ?", (tid,))


def shown(c, tid):
    c._comms_cache.clear()      # (the answer is kept until the log moves: a name learned alone is not that)
    return next(r["talker"] for r in c.comms_query({})["rows"] if r["id"] == tid)


def test_the_station_names_an_untagged_key_up_after_a_restart(tmp_path):
    app = App(replace(cfg(tmp_path), p25_dir=str(tmp_path / "p25"), cad_db=str(tmp_path / "cad.sqlite")))
    app.radios.heard("p25", DISP, NAME)                              # learned before the restart
    assert not app.live.aliases and app.p25.fill_tags
    d = day_dir(tmp_path / "p25")
    ing = app.p25.prime()
    tr_call(d, "307-a-call_1", [(int(DISP), 2.0, 0.3, ""), (int(NOBODY), 2.0, 0.3, ""), (-1, 1.5, 0.0, "")])
    [c] = settled(ing)
    assert [(t.talker, t.tag) for t in c.turns] == [(NAME, NAME), (NOBODY, ""), ("", "")]
    app.stt.client = type("W", (), {"transcribe": lambda self, a, prompt="": ("words", 0.9)})()
    app.stt.start()
    app.p25.on_call(c)
    assert wait(lambda: len(app.cad.store.q("SELECT 1 FROM radio_traffic WHERE radio_id != ''")) == 2)
    got = {r["radio_id"]: r for r in app.cad.store.q("SELECT talker, radio_id, dispatcher FROM radio_traffic")}
    assert (got[DISP]["talker"], got[DISP]["dispatcher"]) == (NAME, 1)
    assert (got[NOBODY]["talker"], got[NOBODY]["dispatcher"]) == (NOBODY, 0)
    assert app.radios.get("p25", DISP)["alias"] == NAME


def test_an_arrived_tag_and_the_logs_alias_win_over_the_stored_one(tmp_path):
    c = cad()
    c.radios.heard("p25", DISP, NAME)
    live = LiveTalk(known=lambda src: c.radios.learned("p25", src))
    assert live.alias(DISP) == NAME and live.alias(NOBODY) == ""
    live.aliases[DISP] = NAME2
    assert live.alias(DISP) == NAME2
    d = day_dir(tmp_path)
    ing = CallIngest(tmp_path, LABELS, on_call=lambda c: None).prime()
    ing.alias_of, ing.fill_tags = live.alias, True
    tr_call(d, "307-b-call_1", [(int(DISP), 2.0, 0.0, "60 Ctrl OP 97")])
    [call] = settled(ing)
    assert [t.talker for t in call.turns] == ["60 Ctrl OP 97"]


def test_the_live_player_names_a_radio_the_log_has_not_since_the_restart():
    c = cad()
    c.radios.heard("p25", DISP, NAME)
    live = LiveTalk(resolve=c.radios.resolve, known=lambda src: c.radios.learned("p25", src))
    live.feed_line(f"SIZEUP-UNIT westchester {DISP} call 307 ")
    [s] = live.state()
    assert s["alias"] == NAME and s["dispatcher"]


def test_record_names_a_bare_id_sent_by_a_station(tmp_path):
    c = cad(tmp_path)
    c.radios.heard("p25", DISP, NAME)
    c.radios.heard("p25", OTHER, NAME2)
    assert row(c, "307-1-call_1", DISP, DISP) == {"talker": NAME, "dispatcher": 1}
    assert row(c, "307-2-call_2", f"{DISP}, {OTHER}", f"{DISP}, {OTHER}") == {"talker": f"{NAME}, {NAME2}",
                                                                             "dispatcher": 1}
    assert row(c, "307-3-call_3", f"{NOBODY}, {DISP}", f"{DISP}, {NOBODY}") == {
        "talker": f"{NOBODY}, {NAME}", "dispatcher": 0}                   # by identity, whatever the order
    assert row(c, "307-4-call_4", DISP, f"{DISP}, {OTHER}") == {"talker": DISP, "dispatcher": 0}   # not one to one
    assert row(c, "307-5-call_5", NOBODY, NOBODY) == {"talker": NOBODY, "dispatcher": 0}
    assert row(c, "307-6-call_6", "60 Ctrl OP 97", DISP) == {"talker": "60 Ctrl OP 97", "dispatcher": 1}
    assert c.radios.get("p25", DISP)["alias"] == NAME
    c.radios.heard("p25", DISP, "")
    c.radios.heard("p25", DISP, DISP)
    assert c.radios.get("p25", DISP)["alias"] == NAME                     # a nameless call changes nothing


def test_another_systems_radio_is_not_named_from_the_county(tmp_path):
    c = cad(tmp_path)
    c.radios.heard("p25", DISP, NAME)
    c.radios.heard("mrrs", DISP, NAME2)
    got = row(c, "9901-1-call_1", DISP, DISP, talkgroup=9901, system="mrrs", source="PD Dispatch")
    assert got == {"talker": DISP, "dispatcher": 0}


def test_a_row_already_stored_bare_is_shown_named_and_a_persons_label_wins(tmp_path):
    c = cad(tmp_path)
    row(c, "307-1-call_1", DISP, DISP)                                    # before the alias was known
    row(c, "307-2-call_2", f"{DISP}, {NOBODY}", f"{DISP}, {NOBODY}")
    row(c, "307-3-call_3", DISP, DISP, rig="E61")
    assert shown(c, "307-1-call_1") == DISP
    c.radios.heard("p25", DISP, NAME)
    assert shown(c, "307-1-call_1") == NAME
    assert shown(c, "307-2-call_2") == f"{NAME}, {NOBODY}"
    assert shown(c, "307-3-call_3") == DISP                               # a row with a rig stays
    c.radios.save({"system": "p25", "radio_id": DISP, "label": "Example console"})
    assert shown(c, "307-1-call_1") == "Example console"
    assert shown(c, "307-2-call_2") == f"Example console, {NOBODY}"
    assert c.store.one("SELECT talker FROM radio_traffic WHERE id = '307-1-call_1'")["talker"] == DISP


def test_the_hub_names_a_station_that_sent_the_bare_id(tmp_path):
    hub = HubApp(hub_cfg(tmp_path))
    hub.radios.heard("p25", DISP, NAME)
    now = time.time()
    hub.apply("traffic", {"id": "307-9-call_9", "source": "Fire/EMS 15", "talkgroup": 307, "start": now - 3, "end": now,
                          "unit": DISP, "radio_id": DISP, "pairs": [[DISP, DISP]], "text": "words", "status": "done",
                          "attach": True}, None)
    assert hub.cad.store.one("SELECT talker, dispatcher FROM radio_traffic WHERE id = '307-9-call_9'") == {
        "talker": NAME, "dispatcher": 1}
