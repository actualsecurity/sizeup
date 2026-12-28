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
    att.drop_audio = lambda tids: (dropped.extend(tids) or len(tids), 0)
    iid = link_one(c, clock, att, live, "mine")
    link_one(c, clock, att, live, "both", iid)
    other = _event_with(c, ["E60"], clock)["id"]
    c.comms.link("both", other, "Val Example")
    att.sync_radio()
    c.record_traffic(tx("fresh", clock.t))              # linked, not copied yet
    c.comms.link("fresh", iid, "Val Example")
    kept = {r["id"] for r in rows(att) if r["incident_id"] == other}
    got = att.delete_audio(iid, "Val Example")
    assert got == {"copies": 2, "recordings": 2, "shared": 1}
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
