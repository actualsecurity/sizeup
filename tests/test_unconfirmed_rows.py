"""The store marks an assignment `unconfirmed` while its Responding or On scene is only worked out (talking.py), on the
rows the app is sent as well as the console's (store.live_guess)."""
from __future__ import annotations

from sizeup.cad.store import Store
from tests.test_auto_release import by_hand
from tests.test_onscene import gone
from tests.test_talking import call, rig, talk  # noqa: F401 - rig: a fixture


def marks(rig, iid) -> set:
    """The units marked on the call: the lists' rows, one call's read and the console's, which have to agree."""
    st = rig.cad.store
    [lean] = [i for i in st.incidents_lean() if i["id"] == iid]
    [console] = [i for i in rig.cad.state()["incidents"] if i["id"] == iid]
    got = [{a["name"] for a in i["assignments"] if a.get("unconfirmed")} for i in (lean, st.full(iid), console)]
    assert got[0] == got[1] == got[2]
    assert got[0] == {m["unit"] for t in ("auto_talking", "auto_onscene") for m in rig.cad.auto.talking._live(t)}
    return got[0]


def test_marked_after_a_guessed_responding(rig):
    iid = call(rig)
    assert marks(rig, iid) == set()
    talk(rig, 100)
    assert marks(rig, iid) == {"E61"}


def test_marked_after_a_guessed_on_scene(rig):
    iid = gone(rig)
    rig.cad.auto.talking.confirm(iid, rig.uid("E61"))     # the Responding mark off: what follows is the on scene's
    assert marks(rig, iid) == set()
    talk(rig, 300, n=3)
    assert marks(rig, iid) == {"E61"}


def test_a_confirmation_alone_moves_the_row(rig):
    iid = call(rig)
    talk(rig, 100)
    st = rig.cad.store
    def row():
        return next(a for i in st.incidents_lean() if i["id"] == iid for a in i["assignments"] if a["name"] == "E61")
    before, rev = row(), st.state_rev
    rig.cad.auto.talking.confirm(iid, rig.uid("E61"))
    after = row()
    assert st.state_rev > rev                        # (the change log reads again)
    assert before == {**after, "unconfirmed": True}  # nothing else moved
    assert marks(rig, iid) == set()


def test_gone_with_the_dispatchers_own_status(rig):
    iid = call(rig)
    talk(rig, 100)
    assert marks(rig, iid) == {"E61"}
    rig.at(130)
    by_hand(rig, "E61", "RS")
    assert marks(rig, iid) == set()


def test_gone_with_a_clear(rig):
    iid = call(rig)
    talk(rig, 100)
    assert marks(rig, iid) == {"E61"}
    rig.at(130)
    by_hand(rig, "E61", "AV")
    assert marks(rig, iid) == set()


def test_never_on_a_status_somebody_said_or_set(rig):
    iid = call(rig)
    by_hand(rig, "E61", "RS")
    talk(rig, 100)
    assert rig.status("E61") == "RS" and marks(rig, iid) == set()


def test_a_database_without_the_tables_marks_nothing():
    st = Store(":memory:")                           # no automation started on it: no auto_steps
    iid = st.create_incident(type="STRU", address="12 Invented Avenue")
    with st.tx() as db:
        uid = db.execute("INSERT INTO units (name, kind, spoken, status, status_at) VALUES ('E61', 'engine', 'engine 61', 'AV', 0)").lastrowid
    st.assign(iid, [uid], "Lt. Test")
    for gone_table in ("", "auto_talking", "auto_onscene"):
        if gone_table:
            st.db.execute(f"DROP TABLE {gone_table}")
        for i in (st.incidents_lean()[0], st.full(iid)):
            assert [a["name"] for a in i["assignments"]] == ["E61"]
            assert "unconfirmed" not in i["assignments"][0]
