"""A write refused part way through a request, after another write of the same request landed (#1100).

The lease lost between the two (sizeup/fence.py): the answer is never 503 {updating} (the console sends that again by
itself, so the part that landed would be applied twice: a second assignment, a note twice) but 409 {partial}, which it
doesn't send again. Refused before anything landed: 503 {updating} as before, and the retry applies it once.
All data here is made up."""

import json
import sqlite3

import pytest

from sizeup import fence as fence_mod
from sizeup.fence import FencedWrite, GuardedConnection, bookkeeping
from tests.test_access import jwt
from tests.test_fenced_reads import Switch, fenced_hub, keys, post  # noqa: F401  (fixtures)
from tests.test_roles import CASEY


def connect(path):
    db = sqlite3.connect(str(path), isolation_level=None, factory=GuardedConnection)
    db.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT)")
    return db


def test_committed_counts_each_write_that_lands_on_this_thread(tmp_path):
    db = connect(tmp_path / "x.sqlite")
    n = fence_mod.committed()
    db.execute("INSERT INTO t VALUES ('a', '1')")                    # autocommit: landed now
    assert fence_mod.committed() == n + 1
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES ('b', '2')")
    db.execute("UPDATE t SET v = '3' WHERE k = 'b'")
    assert fence_mod.committed() == n + 1                            # not until the COMMIT
    db.execute("COMMIT")
    assert fence_mod.committed() == n + 2                            # one transaction: one
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES ('c', '1')")
    db.execute("ROLLBACK")
    assert fence_mod.committed() == n + 2                            # rolled back: nothing landed
    db.execute("BEGIN")
    db.execute("SELECT * FROM t").fetchall()
    db.execute("COMMIT")
    assert fence_mod.committed() == n + 2                            # a read-only transaction
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES ('d', '1')")
    db.execute("SAVEPOINT s")
    db.execute("INSERT INTO t VALUES ('e', '1')")
    db.execute("ROLLBACK TO s")
    db.execute("COMMIT")
    assert fence_mod.committed() == n + 3                            # 'd' landed (ROLLBACK TO keeps it)
    with db:
        db.execute("BEGIN")
        db.execute("INSERT INTO t VALUES ('f', '1')")
    assert fence_mod.committed() == n + 4                            # `with conn:`
    with pytest.raises(ValueError), db:
        db.execute("BEGIN")
        db.execute("INSERT INTO t VALUES ('g', '1')")
        raise ValueError
    assert fence_mod.committed() == n + 4                            # ... rolled back by an error
    with bookkeeping():
        db.execute("INSERT INTO t VALUES ('h', '1')")
    assert fence_mod.committed() == n + 4                            # bookkeeping isn't the request's own


def test_a_transaction_the_lease_ran_out_in_is_not_counted(tmp_path):
    db, sw = connect(tmp_path / "x.sqlite"), Switch()
    db.may_write = sw
    n = fence_mod.committed()
    db.execute("BEGIN")
    db.execute("INSERT INTO t VALUES ('a', '1')")
    sw.ours = False
    with pytest.raises(FencedWrite):
        db.execute("COMMIT")                                         # rolled back, refused
    assert fence_mod.committed() == n and not db.dirty


@pytest.fixture
def hub(fenced_hub, keys, monkeypatch):  # noqa: F811
    from sizeup.cad.automode import AutoDispatch
    monkeypatch.setattr(AutoDispatch, "hand_dispatch", lambda self: None)
    h = fenced_hub
    h.admin = {"Cf-Access-Jwt-Assertion": jwt(keys[0], email=CASEY)}
    code, inc = post(h.url + "/api/cad/incident", {"type": "STRU", "address": "100 Example St"}, h.admin)
    assert code == 200
    h.inc = inc["id"]
    h.e60 = next(u["id"] for u in h.app.cad.store.units() if u["name"] == "E60")
    return h


def assigned(h) -> int:
    return h.app.cad.store.q("SELECT COUNT(*) AS n FROM assignments WHERE incident_id = ? AND unit_id = ?",
                             (h.inc, h.e60))[0]["n"]


def dispatches(h) -> int:
    return h.app.cad.store.q("SELECT COUNT(*) AS n FROM dispatches")[0]["n"]


def test_a_dispatch_refused_after_its_assignment_landed_is_409_partial_not_updating(hub, monkeypatch):
    h = hub
    cad = h.app.cad
    orig = cad._recheck_from

    def then_lose_the_lease(iid, units):                             # store.assign has committed by now
        orig(iid, units)
        h.fence()
    monkeypatch.setattr(cad, "_recheck_from", then_lose_the_lease)
    code, body = post(h.url + f"/api/cad/incident/{h.inc}/dispatch", {"unit_ids": [h.e60], "operator": "Casey"}, h.admin)
    assert code == 409, body
    out = json.loads(body)
    assert out == {"error": "Partly saved: reload", "partial": True} and "updating" not in out
    assert assigned(h) == 1 and dispatches(h) == 0                    # the part that landed, once; the log refused
    assert h.exits                                                    # fence.check() on the refusal (recorded here)


def test_a_dispatch_refused_before_anything_landed_stays_updating_and_its_retry_applies_once(hub):
    h = hub
    sw = Switch()
    h.app.cad.may_write = sw                                          # the lease lost just after the Gate let it in
    sw.ours = False
    code, body = post(h.url + f"/api/cad/incident/{h.inc}/dispatch", {"unit_ids": [h.e60], "operator": "Casey"}, h.admin)
    assert code == 503 and b'"updating": true' in body
    assert assigned(h) == 0 and dispatches(h) == 0
    sw.ours = True                                                    # the console sends it again (to the leader)
    code, out = post(h.url + f"/api/cad/incident/{h.inc}/dispatch", {"unit_ids": [h.e60], "operator": "Casey"}, h.admin)
    assert code == 200, out
    assert assigned(h) == 1 and dispatches(h) == 1


def test_a_note_refused_after_an_earlier_write_of_its_request_is_partial(hub, monkeypatch):
    """Any handler that writes twice: the first commit, then a refusal (here a made-up handler for a note)."""
    from sizeup.cad.api import CadApi
    h = hub
    store = h.app.cad.store

    def twice(self, path, raw, who=None, client=None):
        store.meta_put("made-up-1", "1")                              # lands
        h.fence()
        store.meta_put("made-up-2", "1")                              # refused
        return 200, b'{"ok":true}', "application/json"
    monkeypatch.setattr(CadApi, "post", twice)
    code, body = post(h.url + f"/api/cad/incident/{h.inc}/note", {"text": "Made-up note"}, h.admin)
    assert code == 409 and b'"partial": true' in body
    assert store.meta_get("made-up-1") == "1" and store.meta_get("made-up-2") is None
