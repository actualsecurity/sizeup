"""Three kinds of event (Lists.is_notice, Store.notice): emergency, non-emergency call, notice. A non-emergency call is
dispatched and worked like any call; only its phone alerts stay ordinary. A notice takes units attached only. Invented
addresses and people."""
import pytest

from sizeup.cad.reminders import candidates, config
from sizeup.cad.store import EXPIRED, UNSTAFFED, UNSTAFFED_NE, CadError
from tests.test_cad import Clock, by_name, local, make_cad, texts, uid
from tests.test_push import Hub


def make(cad, typ="STRU", emergency=False, subtype="", **kw):
    return cad.create({"type": typ, "subtype": subtype, "address": "40 Example Rd", "emergency": emergency,
                       "operator": "JD", **kw})["id"]


def status(cad, iid):
    return cad.store.incident(iid)["status"]


def dispatch(cad, iid, unit="E60"):
    return cad.dispatch(iid, {"unit_ids": [uid(cad, unit)], "operator": "JD"})


def rule(cad, key, value, section="event_notice"):
    cad.settings.post(section, {"action": "set", "key": key, "value": value, "operator": "Casey"})


@pytest.fixture
def clock():
    return Clock(local(2026, 12, 7, 12, 0))


@pytest.fixture
def cad(clock):
    c = make_cad(clock=clock)
    yield c
    c.shutdown()


def test_a_non_emergency_call_is_worked_like_a_call(cad, clock):
    iid = make(cad)                                              # the Emergency tick off by hand on a normal type
    assert not cad.store.notice(iid) and status(cad, iid) == "pending"
    assert texts(cad, iid)[0].startswith("Event created (pending, non-emergency)")
    assert cad.recommend(iid, {})["units"]                       # the type's run card
    assert cad.preview(iid, {"unit_ids": [uid(cad, "E60")]})["text"]
    sent = dispatch(cad, iid)
    assert sent["text"] and sent["tones"] and status(cad, iid) == "active"
    cad.upgrade(iid, {"info": "water in the basement", "operator": "JD", "unit_ids": [uid(cad, "E61")]})   # add-on
    assert by_name(cad, "E61")["incident_id"] == iid
    for unit in ("E60", "E61"):
        cad.unit_status(uid(cad, unit), {"status": "AV", "operator": "JD"})
    clock.t += 60
    cad.store.settle_unstaffed()
    assert status(cad, iid) == "pending" and texts(cad, iid)[-1] == UNSTAFFED
    cad.close(iid, {"disposition": cad.lists.codes("dispositions")[0], "operator": "JD"})
    assert status(cad, iid) == "closed"
    assert cad.history()["incidents"][0]["notice"] is False


def test_a_type_with_no_run_card_takes_units_by_hand(cad):
    rule(cad, "SERVICE", "non-emergency", "event_class")
    iid = make(cad, "SERVICE")
    r = cad.recommend(iid, {})
    if r["card"] is None:
        assert r["note"].startswith("No run card")
    assert dispatch(cad, iid)["text"]


def test_a_notice_is_attach_only_as_before(cad, clock):
    iid = make(cad, "NOTIF")
    assert cad.store.notice(iid) and texts(cad, iid)[0].startswith("Event created (non-emergency)")
    assert cad.recommend(iid, {})["card"] is None and "Notice" in cad.recommend(iid, {})["note"]
    for call in (lambda: dispatch(cad, iid), lambda: cad.preview(iid, {"unit_ids": [uid(cad, "E60")]})):
        with pytest.raises(CadError, match="Notice"):
            call()
    cad.attach(iid, {"unit_ids": [uid(cad, "E60")], "operator": "JD"})
    cad.unit_status(uid(cad, "E60"), {"status": "AV", "operator": "JD"})
    clock.t += 60
    cad.store.settle_unstaffed()
    assert texts(cad, iid)[-1] == UNSTAFFED_NE and cad.history()["incidents"][0]["notice"] is True


def test_the_rule_changed_in_settings_moves_an_open_event_both_ways(cad):
    iid = make(cad, "NOTIF")
    rule(cad, "NOTIF", "call")
    assert dispatch(cad, iid)["text"] and status(cad, iid) == "active"
    rule(cad, "NOTIF", "notice")
    assert cad.store.notice(iid) and status(cad, iid) == "active" and by_name(cad, "E60")["incident_id"] == iid
    with pytest.raises(CadError, match="Notice"):
        dispatch(cad, iid, "E61")
    with pytest.raises(CadError, match="Notice"):
        cad.upgrade(iid, {"info": "more", "operator": "JD"})


def test_a_type_edited_or_the_tick_changed_while_open(cad):
    iid = make(cad, "NOTIF")
    cad.update(iid, {"type": "STRU", "emergency": False, "operator": "JD"})
    assert dispatch(cad, iid)["text"]
    cad.update(iid, {"emergency": True, "operator": "JD"})
    assert cad.store.incident(iid)["emergency"] and status(cad, iid) == "active"
    cad.update(iid, {"emergency": False, "operator": "JD"})
    assert not cad.store.notice(iid) and status(cad, iid) == "active"
    with pytest.raises(CadError, match="notice"):                 # an upgrade never turns a call into a notice
        cad.upgrade(iid, {"type": "NOTIF", "operator": "JD"})
    cad.update(iid, {"type": "NOTIF", "operator": "JD"})          # an edit may: the units stay on
    assert cad.store.notice(iid) and status(cad, iid) == "active" and by_name(cad, "E60")["incident_id"] == iid


def test_until_never_closes_a_call(cad, clock):
    idle, worked = make(cad, until_at=local(2026, 12, 7, 13, 0)), make(cad, until_at=local(2026, 12, 7, 13, 0))
    dispatch(cad, worked)
    cad.unit_status(uid(cad, "E60"), {"status": "AV", "operator": "JD"})
    clock.t = local(2026, 12, 7, 13, 5)
    assert cad.expire_until() == [] and {status(cad, idle), status(cad, worked)} <= {"pending", "active"}


def test_a_call_made_a_notice_drops_a_passed_until(cad, clock):
    iid = make(cad, until_at=local(2026, 12, 7, 13, 0))
    clock.t = local(2026, 12, 7, 13, 5)
    cad.update(iid, {"type": "NOTIF", "operator": "JD"})
    assert cad.store.incident(iid)["until_at"] is None
    assert cad.expire_until() == [] and status(cad, iid) == "pending"


def test_until_never_closes_a_notice_that_was_dispatched_as_a_call(cad, clock):
    iid, plain = (make(cad, "NOTIF", until_at=local(2026, 12, 7, 13, 0)) for _ in range(2))
    rule(cad, "NOTIF", "call")
    dispatch(cad, iid)
    cad.unit_status(uid(cad, "E60"), {"status": "AV", "operator": "JD"})
    rule(cad, "NOTIF", "notice")
    clock.t = local(2026, 12, 7, 13, 5)
    assert [d["id"] for d in cad.expire_until()] == [plain]
    assert cad.store.incident(plain)["disposition"] == EXPIRED and status(cad, iid) != "closed"


def test_the_pending_reminder_is_for_calls(cad):
    call, notice = make(cad), make(cad, "NOTIF")
    got = candidates(config({}), cad.store.incidents(), cad.store.units(), cad.lists)
    assert [c["iid"] for c in got if c["kind"] == "pending"] == [call] and notice != call


def test_the_overview_says_which_are_notices(cad):
    call, notice = make(cad), make(cad, "NOTIF")
    by = {o["id"]: o for o in cad.state()["overview"]}
    assert "notice" not in by[call] and by[notice]["notice"] is True


# -- phone alerts: an ordinary one for a non-emergency call, critical only once it is an emergency ----------------------


@pytest.fixture
def hub(tmp_path):
    h = Hub(tmp_path)
    h.phone()
    yield h
    h.svc.store.close()


def levels(hub):
    return [p["aps"].get("interruption-level") for _, p, _ in hub.sns.sent if p["aps"].get("sound")]


def test_a_typed_non_emergency_call_sounds_once_never_critically(hub):
    iid = hub.call(emergency=False)
    hub.tick()
    assert len(levels(hub)) == 1 and levels(hub)[0] != "critical"
    hub.cad.dispatch(iid, {"unit_ids": [uid(hub.cad, "E60")], "operator": "JD"})
    hub.tick()
    hub.cad.unit_status(uid(hub.cad, "E60"), {"status": "AV", "operator": "JD"})
    hub.tick(60)
    hub.cad.store.settle_unstaffed()
    hub.tick()
    assert status(hub.cad, iid) == "pending"
    dispatch(hub.cad, iid)
    hub.tick()
    assert len(levels(hub)) == 1                                  # active -> pending -> active: not heard again
    hub.cad.update(iid, {"emergency": True, "operator": "JD"})
    hub.tick()
    assert levels(hub)[1:] == ["critical"]


def test_a_typed_notice_sends_nothing(hub):
    hub.call(emergency=False, type="NOTIF")
    hub.tick()
    assert hub.sns.sent == []


def test_one_typed_in_before_this_version_never_alerts(hub):
    iid = hub.call(emergency=False)
    hub.cad.store.meta_put("quiet_calls_from", str(hub.clock.t + 1))     # it was made before the hub began to
    hub.tick()
    hub.cad.dispatch(iid, {"unit_ids": [uid(hub.cad, "E60")], "operator": "JD"})
    hub.tick()
    assert hub.sns.sent == []


def test_a_feeds_call_already_alerted_is_not_alerted_again_by_the_new_version(hub):
    hub.call(emergency=False, source="CAD feed")
    hub.tick()
    hub.cad.store.meta_put("quiet_calls_from", str(hub.clock.t + 1))
    hub.svc.store.close()
    hub.svc = hub.make()
    hub.tick(30)
    assert len(levels(hub)) == 1 and levels(hub)[0] != "critical"
