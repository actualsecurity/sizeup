"""A mayday or an emergency button while a non-emergency call is worked: that call counts as an open call of ours
(sizeup/cad/alarms.py, comms.py ACTIVE_CALLS), a notice never does, and another department's alarm still doesn't push.
Invented data; a local stand-in ntfy."""
import time

import pytest

from sizeup.cad import alarms as m
from tests.test_alarms import _notify_stays_local, ntfy, tx  # noqa: F401  (fixtures)
from tests.test_cad import uid
from tests.test_push_ours import FIRE, THEIRS, button, mayday_tx, maydays, outside_unit, pushed, setup


def open_call(cad, *units, typ="STRU", emergency=False):
    iid = cad.create({"type": typ, "address": "100 S Ridge St", "emergency": emergency, "operator": "Lt. Ruiz"})["id"]
    for u in units:
        cad.attach(iid, {"unit_ids": [uid(cad, u)], "status": "RS", "operator": "Lt. Ruiz"})
    return iid


def channels(cad):
    cad.settings_post("alarms", {"action": "set", "key": "channels", "value": ["tg:555"], "operator": "Casey"})


@pytest.mark.parametrize("typ,sent", [("STRU", 1), ("NOTIF", 0)])
def test_an_unidentified_button_on_a_fire_channel_during_a_call(tmp_path, ntfy, typ, sent):  # noqa: F811
    cad = setup(tmp_path, ntfy)
    channels(cad)
    open_call(cad, "E64", typ=typ)
    button(cad, "t-1", source="Ops 5", talkgroup=555)
    assert len(pushed(cad, ntfy)) == sent


@pytest.mark.parametrize("typ,sent", [("STRU", 1), ("NOTIF", 0)])
def test_an_unidentified_mayday_during_a_call(tmp_path, ntfy, typ, sent):  # noqa: F811
    cad = setup(tmp_path, ntfy)
    open_call(cad, "E64", typ=typ)
    mayday_tx(cad, "m-1", radio_id="5550009")
    assert len(maydays(cad, ntfy)) == sent


def test_another_departments_alarms_still_do_not_push(tmp_path, ntfy):  # noqa: F811
    cad = setup(tmp_path, ntfy)
    cad.outside._county = ({"E9901": "Sampletown FD"}, {})
    open_call(cad, "E64")
    button(cad, "t-1", rig=THEIRS, **FIRE)
    button(cad, "t-2", radio_id="5550002", unit="SAMPLETOWN FD", **FIRE)
    mayday_tx(cad, "m-1", radio_id="5550003", unit="SAMPLETOWN FD")
    assert pushed(cad, ntfy) == [] and maydays(cad, ntfy) == []


def test_their_mayday_on_our_non_emergency_scene_is_pushed(tmp_path, ntfy):  # noqa: F811
    cad = setup(tmp_path, ntfy)
    cad.outside._county = ({"E9901": "Sampletown FD", "E9902": "Elm Hollow FD"}, {})
    iid = open_call(cad, "E64")
    outside_unit(cad, iid, "E9901")
    a = mayday_tx(cad, "m-1", radio_id="5550003", unit="ELM HOLLOW FD")           # not listed on it
    assert a["push_note"] == m.PUSH_OUTSIDE_SCENE


def test_an_fg1_mayday_with_no_id_is_the_non_emergency_calls(tmp_path, ntfy):  # noqa: F811
    cad = setup(tmp_path, ntfy)
    iid = open_call(cad, "E64")
    open_call(cad, "E60", typ="NOTIF")
    assert button(cad, "t-1", radio_id="0A0A", at=time.time() + 1)["incident_id"] == iid


def test_an_emergency_on_fg1_still_wins_over_a_non_emergency_call(tmp_path, ntfy):  # noqa: F811
    cad = setup(tmp_path, ntfy)
    fire = open_call(cad, "E64", emergency=True)
    open_call(cad, "E60")
    assert button(cad, "t-1", radio_id="0A0A", at=time.time() + 1)["incident_id"] == fire
