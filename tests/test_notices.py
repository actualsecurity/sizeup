"""Notices (#1349): event types nobody responds to, marked in Settings > Lists and said by the API. Synthetic only."""
import pytest

from sizeup.cad.store import CadError
from sizeup.push import sources as push_sources
from tests.test_api_v1_reads import cad, get, v1_for  # noqa: F401 (cad: the fixture)


def make(c, typ="NOTIF", subtype="", address="200 Example Ave"):
    return c.create({"type": typ, "subtype": subtype, "address": address,
                     "operator": "Casey <casey@example.org>"})["id"]


def notices(c, iid):
    """`notice` as each place serves it: the list, the snapshot, the detail."""
    v1 = v1_for(c)
    one = lambda items: next(i for i in items if i["id"] == str(iid))
    return (one(get(v1, "/api/v1/incidents")[1]["items"]).get("notice"),
            one(get(v1, "/api/v1/snapshot")[1]["incidents"]).get("notice"),
            get(v1, f"/api/v1/incidents/{iid}")[1].get("notice"))


def rev(c, iid):
    return next(i for i in get(v1_for(c), "/api/v1/incidents")[1]["items"] if i["id"] == str(iid))["rev"]


def set_rule(c, key, value):
    c.settings.post("event_notice", {"action": "set", "key": key, "value": value, "operator": "Casey"})


def test_a_notification_is_a_notice_from_the_start_and_an_emergency_never(cad):  # noqa: F811
    n = make(cad)
    assert notices(cad, n) == (True, True, True)
    assert notices(cad, cad.ids[0]) == (None, None, None)                # left out, not false
    assert not cad.lists.is_notice("NOTIF", "", emergency=True)
    before = rev(cad, n)
    with cad.store.tx() as db:                                           # upgraded
        db.execute("UPDATE incidents SET emergency = 1 WHERE id = ?", (n,))
    assert notices(cad, n) == (None, None, None) and rev(cad, n) != before


def test_the_rule_is_by_type_and_subtype_like_the_class_and_is_audited(cad):  # noqa: F811
    set_rule(cad, "NOTIF/WATER", "call")
    assert not cad.lists.is_notice("NOTIF", "WATER") and cad.lists.is_notice("NOTIF", "CAD") and cad.lists.is_notice("NOTIF")
    set_rule(cad, "*/WATER", "notice")
    assert cad.lists.is_notice("SERVICE", "WATER") is not cad.lists.is_emergency("SERVICE", "WATER")
    assert not cad.lists.is_notice("RESCUE", "WATER")                    # an emergency type: the rule waits
    assert not cad.lists.is_notice("NOTIF", "WATER")                     # TYPE/SUBTYPE first
    keys = {r["key"] for r in cad.settings.audit_log("lists")}
    assert {"event_notice/NOTIF/WATER", "event_notice/*/WATER"} <= keys
    for key, value in (("NOTIF", "quiet"), ("NOPE", "notice")):
        with pytest.raises((CadError, ValueError)):
            set_rule(cad, key, value)
    assert cad.lists.is_notification("NOTIF") and not cad.lists.is_notification("RESCUE")   # untouched


def test_a_changed_setting_moves_the_rev(cad):  # noqa: F811
    n = make(cad)
    before = rev(cad, n)
    set_rule(cad, "NOTIF", "call")
    assert notices(cad, n) == (None, None, None) and rev(cad, n) != before
    cad.settings.post("event_notice", {"action": "reset", "key": "NOTIF", "operator": "Casey"})
    assert notices(cad, n) == (True, True, True) and rev(cad, n) == before


def test_a_rule_waits_while_its_type_is_an_emergency_type(cad):  # noqa: F811
    n = make(cad)
    cad.settings.post("event_class", {"action": "set", "key": "NOTIF", "value": "emergency", "operator": "Casey"})
    cad.store.db.execute("UPDATE incidents SET emergency = 0 WHERE id = ?", (n,))      # (a person, for this one event)
    cad.store.rev += 1
    assert notices(cad, n) == (None, None, None) and cad.lists.event_notice["NOTIF"] == "notice"   # kept, unused
    cad.settings.post("event_class", {"action": "reset", "key": "NOTIF", "operator": "Casey"})
    assert notices(cad, n) == (True, True, True)


# -- what the alerts take for an emergency is never a notice (the column stays 0) -------------------------------------


def alert_of(c, iid):
    """The dispatch alert the phones would get for the event now; None: none."""
    now = c.clock()
    return next((a for a in push_sources.dispatches(c, now, now - 3600) if a.id == f"dispatch:{iid}"), None)


def paged(c, iid):
    with c.store.tx() as db:
        c.store.page_emergency(db, iid, "STRU", "", c.clock())


def folded(c, iid):
    other = make(c, "STRU", address="300 Example Ave")
    with c.store.tx() as db:                                              # closed as a duplicate of the notice
        c.store.close_in(db, other, c.lists.codes("dispositions")[0], "Casey", c.clock(), into=iid)


def nested(c, iid):
    card = make(c, "STRU", address="300 Example Ave")
    with c.store.tx() as db:
        db.execute("INSERT INTO page_merges (card_id, into_id, ref, why, offered_at, nested) VALUES (?, ?, 'p1', '', ?, 1)",
                   (card, iid, c.clock()))


@pytest.mark.parametrize("way", [paged, folded, nested])
def test_an_event_the_alerts_call_an_emergency_is_no_notice(cad, way):  # noqa: F811
    n = make(cad)
    was, alert = rev(cad, n), alert_of(cad, n)
    assert notices(cad, n) == (True, True, True) and (alert is None or alert.quiet)
    way(cad, n)
    assert not cad.store.incident(n)["emergency"]                        # the column says nothing
    assert not alert_of(cad, n).quiet                                    # the phones sound an emergency
    assert notices(cad, n) == (None, None, None) and rev(cad, n) != was
    assert cad.store.full(n)["notice"] is False


def test_it_is_a_notice_again_when_the_page_is_taken_off(cad):  # noqa: F811
    n = make(cad)
    nested(cad, n)
    gone = rev(cad, n)
    with cad.store.tx() as db:
        db.execute("UPDATE page_merges SET nested = 0 WHERE into_id = ?", (n,))
    assert notices(cad, n) == (True, True, True) and rev(cad, n) != gone


def test_one_query_for_all_of_them(cad):  # noqa: F811
    for k in range(5):
        make(cad, address=f"{400 + k} Example Ave")
    asked = []
    real = cad.store.q
    cad.store.q = lambda sql, *a: (asked.append(sql), real(sql, *a))[1]
    try:
        cad.store.incidents_lean()
    finally:
        cad.store.q = real
    assert sum("incident_page_emergencies" in s for s in asked) == 1
