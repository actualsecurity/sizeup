"""A rig only the full department rule put on a call is drawn lighter on the console until it goes or something names it
(cad.js lighter(), the hub's `assumed`). In Chromium against a real WebServer and CAD. Invented addresses."""

from __future__ import annotations

import time

from tests.test_reminders_ui import browser, page, shot, site, uid  # noqa: F401 - fixtures


def two_rigs(cad):
    """A call with E60 dispatched by a person and TL2 on it by the rule alone."""
    iid = cad.create({"type": "STRU", "address": "40 Example Rd", "operator": "JD"})["id"]
    cad.dispatch(iid, {"unit_ids": [uid(cad, "E60"), uid(cad, "TL2")], "operator": "JD"})
    db = cad.store.db
    db.execute("INSERT INTO full_rigs (assignment_id, prev, added_at) SELECT id, '', ? FROM assignments WHERE unit_id = ?",
               (time.time(), uid(cad, "TL2")))
    db.commit()
    cad.store.rev += 1
    return iid


LIGHT = """(name) => { const has = (n) => !!n && (n.classList.contains("asm") || !!n.querySelector(".chip.asm"));
  const chip = (sel) => [...document.querySelectorAll(sel)].find((c) => c.textContent.startsWith(name));
  return { queue: has(chip("#q-active .chip.st")), assigned: has([...document.querySelectorAll("#d-units > li")].find((l) => l._rig === name)),
           units: has(document.querySelector(`#units li.urow[data-rem-unit="${name}"]`)) }; }"""


def test_an_assumed_rig_is_lighter_in_every_list_until_it_goes(site, browser):  # noqa: F811
    iid = two_rigs(site.cad)
    pg = page(browser, site)
    pg.wait_for_selector("#q-active .chip.st")
    shot(pg, "overview")
    pg.evaluate(f"selectIncident({iid})")
    pg.wait_for_function("document.querySelectorAll('#d-units > li.ou').length === 2")
    assert pg.evaluate(LIGHT, "TL2") == {"queue": True, "assigned": True, "units": True}
    assert pg.evaluate(LIGHT, "E60") == {"queue": False, "assigned": False, "units": False}
    chip = pg.locator("#q-active .chip.st.asm")
    assert chip.count() == 1 and "Full department: not confirmed yet" in chip.get_attribute("title")
    look = "(sel) => { const s = getComputedStyle(document.querySelector(sel)); return [s.borderTopStyle, s.backgroundColor]; }"
    for sel in ("#q-active .chip.st.asm", "#units li.urow.asm .ust .chip.st", "#d-units li.asm .chip.st"):
        assert pg.evaluate(look, sel) == ["dashed", "rgba(0, 0, 0, 0)"], sel
    shot(pg, "incident")
    bg = "(n) => getComputedStyle(document.querySelector(`#units li.urow[data-rem-unit='${n}']`)).backgroundColor"
    opened = []
    for name in ("E60", "TL2"):                                    # an open tile is highlighted, assumed or not
        pg.evaluate("(n) => { cad.openUnit = units().find((u) => u.name === n).id; renderUnits(); }", name)
        pg.wait_for_function("(n) => document.querySelector(`#units li.urow[data-rem-unit='${n}']`).classList.contains('open')", arg=name)
        pg.evaluate("Promise.all(document.getAnimations().filter((a) => a instanceof CSSTransition).map((a) => a.finished.catch(() => 0)))")
        opened.append(pg.evaluate(bg, name))
    assert opened[0] == opened[1] != "rgba(0, 0, 0, 0)", opened
    pg.evaluate("cad.openUnit = null; renderUnits()")
    site.cad.unit_status(uid(site.cad, "TL2"), {"status": "RS", "operator": "JD"})          # it goes: like any other
    pg.wait_for_function("!document.querySelector('.asm')")
    assert pg.evaluate(LIGHT, "TL2") == {"queue": False, "assigned": False, "units": False}
    assert not pg.errors


def test_the_wall_board_draws_it_lighter_too(site, browser):  # noqa: F811
    two_rigs(site.cad)
    pg = page(browser, site, "/monitor")
    pg.wait_for_function("document.querySelectorAll('.ov-units .chip.st').length === 2")
    light = "(sel) => [...document.querySelectorAll(sel)].map((c) => c.textContent.split(' ')[0])"
    assert pg.evaluate(light, ".ov-units .chip.asm") == ["TL2"]
    assert pg.evaluate(light, "#b-units .asm") == ["TL2"]
    shot(pg, "board")
    assert not pg.errors
