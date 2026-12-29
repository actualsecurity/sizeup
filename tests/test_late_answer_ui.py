"""A save answers late (#1551): by then another call is open, or the form was opened anew. The answer touches only the
form that was sent; a refusal is said with the call's number; the words typed meanwhile stay.

In headless Chromium against a real WebServer and CAD (skipped where Playwright isn't installed), invented calls: each
test holds the save's answer, goes on, and then lets it through.
"""
import json

import pytest

from tests.test_cad import uid
from tests.test_prealert_action_row import browser, site  # noqa: F401  (fixtures)

A, B = "12 Example Ave", "40 Sample St"


def calls(site, **kw):  # noqa: F811
    return [site.cad.create({"type": "ALARM", "subtype": "COMM", "address": a, "operator": "Casey Example", **kw})["id"]
            for a in (A, B)]


def number(site, iid):  # noqa: F811
    return site.cad.store.incident(iid)["number"]


@pytest.fixture
def console(site, browser):  # noqa: F811
    opened = []

    def go():
        ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
        pg = ctx.new_page()
        pg.set_default_timeout(10000)
        pg.route(lambda url: not url.startswith(site.base), lambda route: route.abort())
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))
        pg.goto(site.base + "/cad")
        pg.wait_for_function("typeof cad !== 'undefined' && cad.state && cad.state.incidents")
        pg.fill("#operator", "Casey Example")
        pg.press("#operator", "Tab")
        opened.append((ctx, pg))
        return pg

    yield go
    for ctx, pg in opened:
        assert pg.errors == []
        ctx.close()


def select(pg, iid):
    pg.wait_for_function(f"cad.state.incidents.some((i) => i.id === {iid})")
    pg.evaluate(f"selectIncident({iid})")
    pg.wait_for_function(f"cad.sel === {iid} && !document.querySelector('#d-body').hidden")


class Held:
    """The POSTs to `path`, sent to the hub at once (refuse: not at all), their answers held until release()."""
    def __init__(self, pg, path, refuse=""):
        self.pg, self.path, self.refuse, self.held = pg, f"**{path}", refuse, []
        pg.route(self.path, self.take)

    def take(self, route):
        if route.request.method != "POST":
            return route.fallback()
        self.held.append((route, None if self.refuse else route.fetch()))

    def release(self):
        for _ in range(100):
            if self.held:
                break
            self.pg.wait_for_timeout(50)
        route, answer = self.held.pop()
        with self.pg.expect_response(lambda r: r.request.method == "POST") as got:
            if self.refuse:
                route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": self.refuse}))
            else:
                route.fulfill(response=answer)
        got.value.finished()
        self.pg.wait_for_timeout(200)            # the page's own code after the answer
        self.pg.unroute(self.path)


def toasts(pg):
    return " | ".join(pg.locator(".toasts .toast").all_inner_texts())


def edit(pg, iid, cross):
    select(pg, iid)
    pg.click("#d-edit")
    pg.fill("#e-cross", cross)


def test_a_late_edit_answer_leaves_the_other_calls_form(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    edit(pg, a, "First Pl")
    held = Held(pg, f"/api/cad/incident/{a}")
    pg.click("#edit-save")
    edit(pg, b, "Typed for the other")
    held.release()
    assert pg.is_visible("#edit-form") and pg.input_value("#e-cross") == "Typed for the other"


def test_a_late_edit_answer_leaves_a_form_opened_anew(site, console):  # noqa: F811
    a, _ = calls(site)
    pg = console()
    edit(pg, a, "First Pl")
    held = Held(pg, f"/api/cad/incident/{a}")
    pg.click("#edit-save")
    pg.click("#edit-cancel")
    pg.click("#d-edit")
    pg.fill("#e-cross", "Second thoughts")
    held.release()
    assert pg.is_visible("#edit-form") and pg.input_value("#e-cross") == "Second thoughts"


def test_a_late_edit_refusal_is_said_with_its_calls_number(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    edit(pg, a, "First Pl")
    held = Held(pg, f"/api/cad/incident/{a}", refuse="not this time")
    pg.click("#edit-save")
    edit(pg, b, "Typed for the other")
    held.release()
    assert pg.inner_text("#e-error") == "" and pg.input_value("#e-cross") == "Typed for the other"
    assert number(site, a) in toasts(pg) and "not this time" in toasts(pg)


def test_a_late_close_answer_leaves_the_other_calls_form(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.click("#d-close")
    pg.select_option("#c-disp", index=1)
    held = Held(pg, f"/api/cad/incident/{a}/close")
    pg.click("#c-close")
    select(pg, b)
    pg.click("#d-close")
    pg.select_option("#c-disp", index=2)
    picked = pg.input_value("#c-disp")
    held.release()
    assert pg.is_visible("#close-form") and pg.input_value("#c-disp") == picked


def test_a_late_close_refusal_is_said_with_its_calls_number(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.click("#d-close")
    pg.select_option("#c-disp", index=1)
    held = Held(pg, f"/api/cad/incident/{a}/close", refuse="not this time")
    pg.click("#c-close")
    select(pg, b)
    pg.click("#d-close")
    held.release()
    assert pg.inner_text("#c-error") == "" and number(site, a) in toasts(pg)


def pcfd(site):  # noqa: F811
    site.cad.dispatch_mode({"mode": "pcfd", "operator": "Casey Example"})


def test_a_late_upgrade_answer_leaves_the_other_calls_form(site, console):  # noqa: F811
    pcfd(site)
    a, b = calls(site)
    for iid, unit in ((a, "E60"), (b, "E61")):               # (upgrade is offered once units were sent)
        site.cad.dispatch(iid, {"unit_ids": [uid(site.cad, unit)], "operator": "Casey Example"})
    pg = console()
    select(pg, a)
    pg.click("#u-open")
    pg.select_option("#u-type", "ALARM")
    pg.fill("#u-info", "smoke showing")
    held = Held(pg, f"/api/cad/incident/{a}/upgrade")
    pg.click("#u-send")
    select(pg, b)
    pg.click("#u-open")
    pg.fill("#u-info", "Typed for the other")
    held.release()
    assert pg.is_visible("#upgrade-form") and pg.input_value("#u-info") == "Typed for the other"
    assert pg.is_hidden("#r-preview-box") and number(site, a) in toasts(pg)


def test_a_late_dispatch_answer_is_not_shown_on_the_other_call(site, console):  # noqa: F811
    pcfd(site)
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.wait_for_function("cad.rec && checkedIds().length")
    held = Held(pg, f"/api/cad/incident/{a}/dispatch")
    pg.click("#r-dispatch")
    select(pg, b)
    held.release()
    assert pg.is_hidden("#r-preview-box") and number(site, a) in toasts(pg)


def test_a_late_add_unit_answer_leaves_the_other_calls_box(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.click("#o-open")
    pg.fill("#o-unit", "E60 ")
    held = Held(pg, f"/api/cad/incident/{a}/attach")
    pg.press("#o-unit", "Enter")
    select(pg, b)
    pg.click("#o-open")
    pg.fill("#o-unit", "E6")
    held.release()
    assert pg.is_visible("#o-form") and pg.input_value("#o-unit") == "E6"


def test_a_late_comment_answer_keeps_what_was_typed_since(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.fill("#note-text", "first words")
    held = Held(pg, f"/api/cad/incident/{a}/note")
    pg.press("#note-text", "Enter")
    select(pg, b)
    pg.fill("#note-text", "words for the other call")
    held.release()
    assert pg.input_value("#note-text") == "words for the other call"


def test_a_late_new_call_answer_does_not_take_the_person_away(site, console):  # noqa: F811
    _, b = calls(site)
    pg = console()
    pg.click("#new-incident")
    pg.fill("#f-address", "7 Test Pl")
    pg.select_option("#f-type", "SERVICE")
    held = Held(pg, "/api/cad/incident")
    pg.click("#new-create")
    edit(pg, b, "Typed for the other")
    held.release()
    assert pg.evaluate("cad.sel") == b and pg.input_value("#e-cross") == "Typed for the other"
    assert "created" in toasts(pg)


# ---- Settings: a pick waiting for its button outlives a save's redraw -----------------------------------------------

def settings(console, path):
    pg = console()
    pg.evaluate(f"location.hash = '{path}'")
    return pg


def redrawn(pg):
    pg.evaluate("sLoad({ must: true, fresh: true })")          # what a save's answer does (sPost)


def test_the_next_status_picked_outlives_the_last_adds_redraw(site, console):  # noqa: F811
    pg = settings(console, "#settings/app/lists")
    pg.locator("#settings").get_by_text("Unit statuses", exact=True).first.click()
    pick = pg.locator("#settings form.s-add select[aria-label=Status]")
    add = pg.locator("#settings form.s-add:has(select[aria-label=Status]) button[type=submit]")
    first, _, third = pick.locator("option").evaluate_all("(o) => o.slice(0, 3).map((x) => x.value)")
    held = Held(pg, "/api/cad/settings/status_flow")
    pick.select_option(first)
    add.click()
    pg.wait_for_function(f"![...document.querySelectorAll('select[aria-label=Status] option')].some((o) => o.value === '{first}')")
    pick.select_option(third)
    held.release()
    assert pick.input_value() == third


@pytest.mark.parametrize("button, label", [("Merge", "Merge into"), ("Move", "Move to")])
def test_where_a_tone_entry_goes_outlives_a_saves_redraw(site, console, button, label):  # noqa: F811
    for a, b, town in ((580.0, 2382.0, "Northtown"), (600.9, 1500.0, "Southtown"), (700.0, 1600.0, "Westtown")):
        site.cad.settings.post("tones", {"action": "set", "a_hz": a, "b_hz": b, "places": [town], "service": "fire",
                                         "operator": "Casey Example"})
    pg = settings(console, "#settings/app/radio/tones")
    pg.wait_for_function("typeof S !== 'undefined' && S.data && S.data.tones && S.data.tones.entities.length")
    if button == "Move":                                            # an entry's pairs are folded
        pg.evaluate("S.toneOpen.add(S.data.tones.entities.find((e) => e.name.includes('Westtown')).key); sRender(true)")
    pg.locator("#settings-tones").get_by_role("button", name=button, exact=True).first.click()
    pick = pg.get_by_label(label)
    want = pick.locator("option").nth(1).get_attribute("value")
    pick.select_option(want)
    redrawn(pg)
    pg.wait_for_timeout(300)
    assert pick.input_value() == want


# ---- another call opened: its forms start empty; a question answered late still goes to the call it named -----------

UPGRADE = ("#u-info", "#u-remarks")


def dispatched(site):  # noqa: F811
    pcfd(site)
    a, b = calls(site)
    for iid, unit in ((a, "E60"), (b, "E61")):
        site.cad.dispatch(iid, {"unit_ids": [uid(site.cad, unit)], "operator": "Casey Example"})
    return a, b


def type_upgrade(pg):
    pg.click("#u-open")
    pg.select_option("#u-type", "ALARM")
    for box in UPGRADE:
        pg.fill(box, "for the first call")
    pg.check("#u-full")


def upgrade_boxes(pg):
    return [pg.input_value("#u-type"), *(pg.input_value(b) for b in UPGRADE), pg.is_checked("#u-full")]


def test_the_disposition_picked_for_one_call_is_not_on_the_next(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.click("#d-close")
    pg.select_option("#c-disp", index=1)
    select(pg, b)
    pg.click("#d-close")
    assert pg.input_value("#c-disp") == ""


def test_the_upgrade_typed_for_one_call_is_not_on_the_next(site, console):  # noqa: F811
    a, b = dispatched(site)
    pg = console()
    select(pg, a)
    empty = upgrade_boxes(pg)
    type_upgrade(pg)
    select(pg, b)
    pg.click("#u-open")
    assert upgrade_boxes(pg) == empty


def test_a_redraw_of_the_same_call_keeps_what_is_being_typed(site, console):  # noqa: F811
    a, _ = dispatched(site)
    pg = console()
    select(pg, a)
    type_upgrade(pg)
    pg.click("#d-close")
    pg.select_option("#c-disp", index=1)
    pg.fill("#r-remarks", "still typing")
    typed = [*upgrade_boxes(pg), pg.input_value("#c-disp"), pg.input_value("#r-remarks")]
    site.cad.note(a, {"text": "heard on the air", "operator": "Robin Example"})          # a state push for this call
    pg.wait_for_function("document.querySelector('#d-cmts-list').textContent.includes('heard on the air')")
    select(pg, a)                                                                       # (and picked again)
    assert [*upgrade_boxes(pg), pg.input_value("#c-disp"), pg.input_value("#r-remarks")] == typed


def test_the_dispatch_remarks_are_the_calls_own(site, console):  # noqa: F811
    pcfd(site)
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.fill("#r-remarks", "for the first call")
    select(pg, b)
    assert pg.input_value("#r-remarks") == ""


@pytest.mark.parametrize("button, status", [("#c-close", "closed"), ("#d-dismiss", "dismissed")])
def test_a_hydrant_question_answered_late_goes_to_the_call_it_named(site, console, button, status):  # noqa: F811
    a, b = calls(site)
    if button == "#d-dismiss":                                        # a page waiting in the queue
        a = site.cad.store.create_incident(type="ALARM", address=A, source="60 Control page", source_ref="monitor:q",
                                           status="queued")
    pg = console()
    select(pg, a)
    pg.evaluate("() => { Notif.confirmClose = () => new Promise((r) => { window.answer = r; }); }")   # it stays up
    pg.on("dialog", lambda d: d.accept(""))                                                  # (Dismiss: why?)
    if button == "#c-close":
        pg.click("#d-close")
        pg.select_option("#c-disp", index=1)
    pg.click(button)
    pg.wait_for_function("!!window.answer")
    select(pg, b)
    with pg.expect_response(lambda r: r.request.method == "POST" and f"/incident/{a}/" in r.url, timeout=5000):
        pg.evaluate("window.answer({})")
    assert site.cad.store.incident(a)["status"] == status
    assert site.cad.store.incident(b)["status"] == "pending" and pg.evaluate("cad.sel") == b


# ---- the comment box keeps each call's words; the notice card's unit pick is not the next call's ----------------------

def note_box(pg):
    return pg.input_value("#note-text"), pg.locator("#note-tags .chip").all_inner_texts()


def type_note(pg):
    pg.fill("#note-text", "@E60 first call's words @Example Park")
    pg.evaluate("() => { noteTag.places.push({ label: 'Example Park', lat: 41, lon: -73 }); syncNoteTags(); }")


def test_each_call_keeps_its_own_comment_draft(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    type_note(pg)
    mine = note_box(pg)
    assert mine[1]
    select(pg, b)
    assert note_box(pg) == ("", [])
    pg.fill("#note-text", "second call's words")
    select(pg, a)
    assert note_box(pg) == mine
    assert pg.evaluate("noteTag.places.map((p) => p.label)") == ["Example Park"]
    select(pg, b)
    assert note_box(pg) == ("second call's words", [])


def test_a_sent_comment_clears_its_own_draft_only(site, console):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.fill("#note-text", "kept for later")
    select(pg, b)
    pg.fill("#note-text", "sent now")
    with pg.expect_response(lambda r: r.request.method == "POST"):
        pg.press("#note-text", "Enter")
    pg.wait_for_function("!document.querySelector('#note-text').value")
    select(pg, a)
    assert pg.input_value("#note-text") == "kept for later"
    select(pg, b)
    assert pg.input_value("#note-text") == ""


@pytest.mark.parametrize("back", [False, True])
def test_a_late_comment_answer_clears_the_draft_of_its_call(site, console, back):  # noqa: F811
    a, b = calls(site)
    pg = console()
    select(pg, a)
    pg.fill("#note-text", "the same words")
    held = Held(pg, f"/api/cad/incident/{a}/note")
    pg.press("#note-text", "Enter")
    select(pg, b)
    pg.fill("#note-text", "the same words")                           # (typed for this one too: its own)
    if back:
        select(pg, a)
    held.release()
    select(pg, a)
    assert pg.input_value("#note-text") == ""
    select(pg, b)
    assert pg.input_value("#note-text") == "the same words"


def notices(site):  # noqa: F811
    # (a feed's, not one that stays up by itself: those have no attach card)
    return [site.cad.store.create_incident(type="NOTIF", address=a, source="CAD feed", source_ref=f"x:{a}",
                                           status="pending") for a in (A, B)]


def pick_unit(pg, site, iid):  # noqa: F811
    select(pg, iid)
    pg.wait_for_selector("#a-unit", state="visible")
    pg.select_option("#a-unit", str(uid(site.cad, "E60")))


def test_the_unit_picked_on_one_notice_is_not_picked_on_the_next(site, console):  # noqa: F811
    a, b = notices(site)
    pg = console()
    pick_unit(pg, site, a)
    select(pg, b)
    assert pg.input_value("#a-unit") == ""


def test_a_push_for_the_same_call_keeps_the_draft_and_the_unit_picked(site, console):  # noqa: F811
    a, _ = notices(site)
    pg = console()
    pick_unit(pg, site, a)
    pg.fill("#note-text", "still typing")
    site.cad.note(a, {"text": "heard on the air", "operator": "Robin Example"})
    pg.wait_for_function("document.querySelector('#d-cmts-list').textContent.includes('heard on the air')")
    select(pg, a)
    assert pg.input_value("#note-text") == "still typing" and pg.input_value("#a-unit") == str(uid(site.cad, "E60"))


# ---- the call already open picked again, and a form opened again, are the same call's ----------------------------------

def test_a_preview_on_its_way_outlives_the_open_call_picked_again(site, console):  # noqa: F811
    pcfd(site)
    a, _ = calls(site)
    pg = console()
    select(pg, a)
    pg.wait_for_function("cad.rec && checkedIds().length")
    held = Held(pg, f"/api/cad/incident/{a}/preview")
    pg.click("#r-preview")
    select(pg, a)                                                     # (its row, its pin, a notification of it)
    held.release()
    assert pg.is_visible("#r-preview-box") and pg.inner_text("#r-preview-title").startswith("Preview")


def send_upgrade_then_reopen(pg, a):
    select(pg, a)
    type_upgrade(pg)
    held = Held(pg, f"/api/cad/incident/{a}/upgrade")
    pg.click("#u-send")
    pg.click("#u-open")                                               # closed, and opened again
    pg.click("#u-open")
    return held


def test_an_upgrade_sent_is_not_left_in_the_form_opened_again(site, console):  # noqa: F811
    a, _ = dispatched(site)
    pg = console()
    select(pg, a)
    empty = upgrade_boxes(pg)
    held = send_upgrade_then_reopen(pg, a)
    held.release()
    assert upgrade_boxes(pg) == empty
    assert pg.is_visible("#upgrade-form") and pg.inner_text("#r-preview-title").startswith("Upgrade #")


def test_words_typed_since_an_upgrade_was_sent_stay(site, console):  # noqa: F811
    a, _ = dispatched(site)
    pg = console()
    held = send_upgrade_then_reopen(pg, a)
    pg.fill("#u-info", "and now this")
    held.release()
    assert pg.input_value("#u-info") == "and now this" and pg.is_visible("#upgrade-form")
    assert pg.inner_text("#r-preview-title").startswith("Upgrade #")
