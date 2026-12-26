"""Notices (#1349): event types nobody responds to, marked in Settings > Lists and said by the API. Synthetic only."""
import pytest

from sizeup.cad.store import CadError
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
    assert cad.lists.is_notice("RESCUE", "WATER")                        # */SUBTYPE before TYPE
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
