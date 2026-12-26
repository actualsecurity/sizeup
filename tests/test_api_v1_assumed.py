"""`assumed` on a unit of a call and of the board: a rig only the full department rule put there. Synthetic only."""
from tests.test_api_v1_reads import cad, get, uid, v1_for  # noqa: F401 (cad: the fixture)


def seen(c, iid):
    """{where: (E60's `assumed`, the object's rev)} as each place serves it."""
    v1 = v1_for(c)
    one = lambda items, k, v: next(i for i in items if i[k] == v)
    listed = one(get(v1, "/api/v1/incidents")[1]["items"], "id", str(iid))
    detail = get(v1, f"/api/v1/incidents/{iid}")[1]
    board = one(get(v1, "/api/v1/units")[1]["items"], "name", "E60")
    return {"list": (one(listed["units"], "name", "E60").get("assumed"), listed["rev"]),
            "detail": (one(detail["units"], "name", "E60").get("assumed"), detail["rev"]),
            "unit": (board.get("assumed"), board["rev"])}


def mark(c, iid, firm_at=None):
    with c.store.tx() as db:
        aid = db.execute("SELECT id FROM assignments WHERE incident_id = ? AND unit_id = ?", (iid, uid(c, "E60"))).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO full_rigs (assignment_id, prev, added_at, firm_at) VALUES (?, 'AQ', ?, ?)",
                   (aid, c.clock(), firm_at))


def test_an_assumed_rig_says_so_until_something_says_it_went_and_the_revs_move(cad):  # noqa: F811
    iid = cad.ids[0]
    before = seen(cad, iid)
    assert {k: v[0] for k, v in before.items()} == {"list": None, "detail": None, "unit": None}   # left out
    mark(cad, iid)
    maybe = seen(cad, iid)
    assert {k: v[0] for k, v in maybe.items()} == {"list": True, "detail": True, "unit": True}
    assert all(maybe[k][1] != before[k][1] for k in maybe)
    mark(cad, iid, firm_at=cad.clock())
    firm = seen(cad, iid)
    assert {k: v[0] for k, v in firm.items()} == {"list": None, "detail": None, "unit": None}
    assert all(firm[k][1] != maybe[k][1] for k in firm)
