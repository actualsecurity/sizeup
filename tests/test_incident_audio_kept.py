"""An incident's radio audio is kept until a platform admin deletes it (#440, sizeup/attachments.py): the copy never
expires, a person's unlink gives it a date and deletes nothing, and the delete takes the incident's audio only.

Invented data, a fake S3 (tests/test_attachments.py) and the CAD's own radio log (tests/test_radios.py)."""

from __future__ import annotations

from types import SimpleNamespace

from sizeup import attachments as att_mod
from sizeup.cad.api import CadApi, needs
from sizeup.cloud.hub import HubApp
from sizeup.cloud.hubstore import AudioDb
from tests.test_attachments import store_for
from tests.test_page_nest import scene, streets  # noqa: F401 - the page scene's street map
from tests.test_radios import Clock, _event_with, cad, tx
from tests.test_roles import AMY, CASEY, JORDAN, call, people

YEARS = 3 * att_mod.RETENTION_S


def setup_(tmp_path):
    clock, live = Clock(), {}
    c = cad(tmp_path, clock)
    att = store_for(c.store, clock=clock)
    att.audio = live.get
    return c, clock, att, att.fake, live


def rows(att):
    return att.store.q("SELECT * FROM attachments WHERE kind = 'radio' ORDER BY incident_id, ref")


def link_one(c, clock, att, live, tid="t-1", iid=None):
    if iid is None:
        iid = _event_with(c, ["E63"], clock)["id"]
    c.record_traffic(tx(tid, clock.t))
    live[tid] = b"RIFF" + tid.encode()
    c.comms.link(tid, iid, "Val Example")
    clock.t += att_mod.SETTLE_S + 60
    att.sync_radio()
    return iid


def test_a_copy_on_an_incident_never_expires_and_plays_when_the_live_clip_is_gone(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    link_one(c, clock, att, live)
    assert rows(att)[0]["expires_at"] == att_mod.NEVER
    clock.t += YEARS
    att.sweep()
    assert rows(att)[0]["status"] == "stored"
    live.clear()
    assert att.has("t-1") and att.clip("t-1") == b"RIFFt-1"
    assert not s3.bypassed


def test_copies_from_before_are_kept_too_and_ones_already_marked_expired_come_back(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    link_one(c, clock, att, live)
    for status in ("stored", "expired"):
        att._set(rows(att)[0]["id"], status=status, expires_at=clock.t - 1)
        att.sweep()
        r = rows(att)[0]
        assert (r["status"], r["expires_at"]) == ("stored", att_mod.NEVER)


def test_a_transmission_linked_a_year_later_is_still_copied(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    iid = _event_with(c, ["E63"], clock)["id"]
    c.record_traffic(tx("old", clock.t))
    live["old"] = b"RIFFold"
    clock.t += YEARS
    c.comms.link("old", iid, "Val Example")
    assert att.sync_radio() == 1 and att.has("old")


def test_a_later_link_takes_the_audio_from_another_incidents_copy(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    link_one(c, clock, att, live)
    other = _event_with(c, ["E60"], clock)["id"]
    live.clear()
    c.comms.link("t-1", other, "Val Example")
    assert att.sync_radio() == 1
    assert [r["expires_at"] for r in rows(att)] == [0, 0]
    assert all('"audio.wav"' in r["objects"] for r in rows(att))


def test_a_person_taking_it_off_gives_it_a_date_and_deletes_nothing(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    iid = link_one(c, clock, att, live)
    clock.t += YEARS
    c.comms.unlink("t-1", iid, "Val Example")
    att.unlinked("t-1", iid)
    att.sweep()
    r = rows(att)[0]
    assert r["status"] == "stored" and r["expires_at"] == clock.t + att_mod.UNLINKED_S
    clock.t += att_mod.UNLINKED_S - 60
    att.sweep()
    assert rows(att)[0]["status"] == "stored"
    c.comms.link("t-1", iid, "Val Example")           # put back: kept for good again
    att.sweep()
    assert rows(att)[0]["expires_at"] == att_mod.NEVER and not s3.bypassed


def test_taken_off_soon_it_keeps_its_year(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    iid = link_one(c, clock, att, live)
    made = rows(att)[0]["created_at"]
    c.comms.unlink("t-1", iid, "Val Example")
    att.unlinked("t-1", iid)
    assert rows(att)[0]["expires_at"] == made + att_mod.RETENTION_S


def test_the_delete_takes_this_incidents_audio_only_and_never_copies_it_again(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    dropped = []
    att.drop_audio = lambda tids: (dropped.extend(tids) or list(tids), 0)
    iid = link_one(c, clock, att, live, "mine")
    link_one(c, clock, att, live, "both", iid)
    other = _event_with(c, ["E60"], clock)["id"]
    c.comms.link("both", other, "Val Example")
    att.sync_radio()
    c.record_traffic(tx("fresh", clock.t))              # linked, not copied yet
    c.comms.link("fresh", iid, "Val Example")
    kept = {r["id"] for r in rows(att) if r["incident_id"] == other}
    got = att.delete_audio(iid, "Val Example")
    number = c.store.incident(other)["number"]
    assert got == {"copies": 2, "recordings": 2, "shared": 1,
                   "said": f"Radio audio of 2 transmissions deleted; 1 still on {number}, kept there"}
    assert dropped == ["fresh", "mine"]
    assert {r["status"] for r in rows(att) if r["incident_id"] == iid} == {"deleted"}
    assert {r["status"] for r in rows(att) if r["id"] in kept} == {"stored"}
    assert att.has("both") and not att.has("mine")
    clock.t += att_mod.SETTLE_S + 60
    assert att.sync_radio() == 0
    att.sweep()
    assert {r["status"] for r in rows(att) if r["incident_id"] == iid} == {"deleted"}
    assert any("radio audio of the incident" in a["detail"] and a["who"] == "Val Example"
               for a in att.audit_rows(iid=iid))


def test_only_a_platform_admin_may_delete(tmp_path):
    assert needs("/api/cad/incident/7/audio/delete", {}) == "platform"


def test_the_live_store_deletes_just_what_it_is_told(tmp_path):
    a = AudioDb(tmp_path / "audio.sqlite")
    for cid in ("one", "two"):
        a.put(cid, b"RIFF" + cid.encode())
    assert a.delete_clips(["one", "none"]) == (1, 0)
    assert not a.has("one") and a.has("two")
    a.close()


def test_the_route_is_an_admins_unlinking_sets_a_date_and_both_are_wired(tmp_path):
    clock, live = Clock(), {}
    c = cad(tmp_path, clock)
    c.attachments = att = store_for(c.store, clock=clock)
    att.audio = live.get
    people(c)
    iid = link_one(c, clock, att, live)
    api = CadApi(c)
    path = f"/api/cad/incident/{iid}/audio/delete"
    c.unlink_traffic(iid, {"traffic_id": "t-1", "operator": "Val Example"})
    assert rows(att)[0]["expires_at"] > clock.t
    assert call(api, path, {}, JORDAN)[0] == 403 and call(api, path, {}, AMY)[0] == 403
    assert rows(att)[0]["status"] == "stored" and not att.fake.bypassed
    code, out = call(api, path, {}, CASEY)
    assert code == 200 and out["copies"] == 1 and rows(att)[0]["status"] == "deleted" and att.fake.objects == {}
    assert any(x["summary"].startswith("Deleted the radio audio") for x in c.activity.rows(CASEY, "", None, 20))


def test_the_hub_plays_the_incidents_copy_once_the_live_clip_is_gone(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    link_one(c, clock, att, live)
    a = AudioDb(tmp_path / "audio.sqlite")
    hub = SimpleNamespace(audio=a, attachments=att)
    hub._incident_clip = lambda cid: HubApp._incident_clip(hub, cid)
    assert HubApp.has_clip(hub, "t-1") and HubApp.clip(hub, "t-1") == b"RIFFt-1"
    s3.fail = lambda method, key: method == "GET"
    assert HubApp.clip(hub, "t-1") is None                  # S3 in trouble: no clip just now, never an error page
    assert not HubApp.has_clip(hub, "nothing") and HubApp.clip(hub, "nothing") is None
    a.close()


# -- what another incident has is its own -----------------------------------------------------------------------------


def two_calls(tmp_path):
    """One transmission on calls A and B, with a live clip."""
    c, clock, att, s3, live = setup_(tmp_path)

    def drop(tids):
        return [t for t in tids if live.pop(t, None) is not None], 0
    att.drop_audio = drop
    a = link_one(c, clock, att, live, "t-1")
    b = _event_with(c, ["E60"], clock)["id"]
    c.comms.link("t-1", b, "Val Example")
    att.sync_radio()
    return c, clock, att, live, a, b


def statuses(att):
    return {r["incident_id"]: r["status"] for r in rows(att)}


def test_deleted_on_a_then_b_it_is_gone_and_a_again_says_so(tmp_path):
    c, clock, att, live, a, b = two_calls(tmp_path)
    got = att.delete_audio(a, "Val Example")
    assert got["shared"] == 1 and c.store.incident(b)["number"] in got["said"] and "t-1" in live
    assert statuses(att) == {a: "deleted", b: "stored"} and att.has("t-1")
    got = att.delete_audio(b, "Val Example")
    assert got == {"copies": 1, "recordings": 1, "shared": 0, "said": "Radio audio of 1 transmission deleted"}
    assert not live and not att.has("t-1") and att.fake.objects == {}
    assert att.delete_audio(a, "Val Example")["said"] == "No radio audio deleted"
    clock.t += att_mod.SETTLE_S
    assert att.sync_radio() == 0


def test_a_link_moved_from_a_to_b_leaves_as_copy_and_the_live_clip(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    att.drop_audio = lambda tids: ([t for t in tids if live.pop(t, None) is not None], 0)
    a = link_one(c, clock, att, live, "t-1")
    b = _event_with(c, ["E60"], clock)["id"]
    with c.store.tx() as db:                       # (the app's own move: no person took it off)
        db.execute("UPDATE radio_links SET incident_id = ? WHERE traffic_id = 't-1'", (b,))
    att.sync_radio()
    got = att.delete_audio(b, "Val Example")
    assert statuses(att) == {a: "stored", b: "deleted"} and "t-1" in live and att.has("t-1")
    assert got["said"] == f"No radio audio deleted; 1 still on {c.store.incident(a)['number']}, kept there"


def merge(c, db, a, b):
    c.store.close_in(db, a, c.store.lists.disposition_codes[0], "Val Example", c.store.clock(), into=b)


def test_a_merged_incidents_copy_goes_with_the_one_it_was_merged_into(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    att.drop_audio = lambda tids: ([t for t in tids if live.pop(t, None) is not None], 0)
    a = link_one(c, clock, att, live, "t-1")
    b = _event_with(c, ["E60"], clock)["id"]
    with c.store.tx() as db:
        db.execute("UPDATE radio_links SET incident_id = ? WHERE traffic_id = 't-1'", (b,))
        merge(c, db, a, b)
    att.sync_radio()
    got = att.delete_audio(b, "Val Example")
    assert statuses(att) == {a: "deleted", b: "deleted"} and not live and att.fake.objects == {}
    assert got["said"] == "Radio audio of 1 transmission deleted"


def test_a_merge_undone_afterwards_no_longer_takes_the_other_copy(tmp_path):
    """A card merged into a call, then taken back out: the call's delete leaves the card's copy."""
    c, clock, att, s3, live = setup_(tmp_path)
    att.drop_audio = lambda tids: ([t for t in tids if live.pop(t, None) is not None], 0)
    a = link_one(c, clock, att, live, "t-1")
    b = _event_with(c, ["E60"], clock)["id"]
    c.comms.link("t-1", b, "Val Example")
    with c.store.tx() as db:
        merge(c, db, a, b)
    c.reopen(a, {"operator": "Val Example"})
    att.sync_radio()
    att.delete_audio(b, "Val Example")
    assert statuses(att) == {a: "stored", b: "deleted"} and "t-1" in live


def test_another_systems_clip_on_the_incident_is_left_alone(tmp_path):
    c, clock, att, s3, live = setup_(tmp_path)
    dropped = []
    att.drop_audio = lambda tids: (dropped.extend(tids) or [], 0)
    iid = _event_with(c, ["E63"], clock)["id"]
    c.record_traffic(tx("theirs", clock.t))
    with c.store.tx() as db:
        db.execute("UPDATE radio_traffic SET system = 'mrrs' WHERE id = 'theirs'")
    live["theirs"] = b"RIFF"
    c.comms.link("theirs", iid, "Val Example")
    got = att.delete_audio(iid, "Val Example")
    assert dropped == [] and rows(att) == [] and got["said"] == "No radio audio deleted"


# -- a page card merged into the call ---------------------------------------------------------------------------------


def linked_on_a_card(tmp_path):
    """A call, a queued page card with a transmission a person linked to it, the card merged into the call."""
    rig, call_, card = scene(tmp_path, "9 Elsewhere Road", "structure fire")
    c, live = rig.cad, {"t-1": b"RIFFt-1"}
    c.attachments = att = store_for(c.store, clock=c.store.clock)
    att.audio = live.get
    att.drop_audio = lambda tids: ([t for t in tids if live.pop(t, None) is not None], 0)
    c.record_traffic(tx("t-1", c.store.clock() - att_mod.SETTLE_S - 60))
    assert c.comms.link("t-1", card, "Val Example")["linked"]
    att.sync_radio()
    c.merge(card, {"into": call_, "operator": "Val Example"})
    assert att.has("t-1") and statuses(att) == {card: "stored"}
    return c, att, live, call_, card


def test_delete_on_the_call_takes_what_a_merged_page_card_holds(tmp_path):
    c, att, live, call_, card = linked_on_a_card(tmp_path)
    got = att.delete_audio(call_, "Val Example")
    assert got["said"] == "Radio audio of 1 transmission deleted"
    assert not live and att.fake.objects == {} and set(statuses(att).values()) == {"deleted"}


def test_after_the_merge_is_undone_it_is_the_cards_again(tmp_path):
    c, att, live, call_, card = linked_on_a_card(tmp_path)
    c.merge(card, {"undo": True, "operator": "Val Example"})
    got = att.delete_audio(call_, "Val Example")
    assert got["said"] == "No radio audio deleted"
    assert "t-1" in live and statuses(att) == {card: "stored"} and att.has("t-1")
