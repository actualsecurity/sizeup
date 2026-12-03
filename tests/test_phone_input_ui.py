"""The phone boxes format as you type (static/fieldcheck.js watchPhone) in headless Chromium: typing digit by digit, messy
pastes, deleting in the middle, 14 digits, an extension. Invented 555 numbers only. Skipped where Playwright isn't installed."""
import pytest

from tests.test_reminders_ui import browser, page, site  # noqa: F401  (fixtures)

BOX = "#f-phone"
CARET = "document.querySelector('#f-phone').selectionStart"


@pytest.fixture
def box(browser, site):  # noqa: F811
    pg = page(browser, site)
    pg.click("#new-incident")
    pg.wait_for_selector(BOX)
    pg.click(BOX)
    return pg


def val(pg):
    return pg.input_value(BOX)


def bad(pg):
    return pg.get_attribute(BOX, "aria-invalid") == "true"


def paste(pg, text):
    """A paste as the browser delivers it: an InputEvent insertFromPaste."""
    pg.evaluate("""t => { const i = document.querySelector('#f-phone'); i.focus(); i.value = t;
      i.dispatchEvent(new InputEvent('input', {inputType: 'insertFromPaste', data: t, bubbles: true})); }""", text)


def test_both_boxes_are_tel(box):
    assert box.get_attribute(BOX, "inputmode") == "tel" and box.get_attribute("#e-phone", "inputmode") == "tel"


def test_typing_digit_by_digit(box):
    want = ["(2", "(20", "(203", "(203) 4", "(203) 45", "(203) 455", "(203) 455-5", "(203) 455-55", "(203) 455-555",
            "(203) 455-5555"]
    for ch, shown in zip("2034555555", want):
        box.keyboard.type(ch)
        assert val(box) == shown
    assert not bad(box)


def test_leading_one_dropped_and_14_digits_stop_at_10(box):
    box.keyboard.type("1")
    assert val(box) == ""
    box.keyboard.type("20345555555555")
    assert val(box) == "(203) 455-5555"


def test_area_code_and_exchange_rules_flag_red_with_a_reason(box):
    box.keyboard.type("0")
    assert bad(box) and "area code" in box.get_attribute(BOX, "title")
    box.keyboard.press("Backspace")
    box.keyboard.type("2031")
    assert bad(box) and "exchange" in box.get_attribute(BOX, "title")


def test_extension(box):
    box.keyboard.type("2034555555x")
    assert val(box) == "(203) 455-5555 x"
    box.keyboard.type("1234567")
    assert val(box) == "(203) 455-5555 x123456" and not bad(box)
    for _ in range(7):
        box.keyboard.press("Backspace")
    assert val(box) == "(203) 455-5555"
    box.keyboard.type("#9")
    assert val(box) == "(203) 455-5555 x9"


@pytest.mark.parametrize("text", ["+1 203.455.5555", "1-203-455-5555", "(203) 455 5555", " 203-455-5555 ", "+1 (203) 455-5555"])
def test_messy_pastes(box, text):
    paste(box, text)
    assert val(box) == "(203) 455-5555" and not bad(box)


def test_paste_with_extension(box):
    paste(box, "203.455.5555 ext. 12")
    assert val(box) == "(203) 455-5555 x12" and not bad(box)


def test_paste_too_long_keeps_10_and_flags(box):
    paste(box, "20345555555555")
    assert val(box) == "(203) 455-5555" and bad(box) and "x for an extension" in box.get_attribute(BOX, "title")
    box.keyboard.press("Backspace")                       # the next edit clears the flag (9 digits: the usual reason)
    assert "x for an extension" not in box.get_attribute(BOX, "title")


def test_typing_in_the_middle_keeps_the_caret(box):
    box.keyboard.type("2034555555")
    for _ in range(9):                                    # between "203" and ")"
        box.keyboard.press("ArrowLeft")
    box.keyboard.type("9")                                # the last digit is pushed out: still 10
    assert val(box) == "(203) 945-5555"
    assert box.evaluate(CARET) == 7                       # right after the 9
    box.keyboard.type("6")
    assert val(box) == "(203) 964-5555" and box.evaluate(CARET) == 8


def test_backspace_over_a_separator_deletes_the_digit_before_it(box):
    box.keyboard.type("2034555")
    box.keyboard.press("ArrowLeft")                       # just before the last digit
    box.keyboard.press("Backspace")                       # over "-"
    assert val(box) == "(203) 455" and box.evaluate(CARET) == 8
    box.evaluate("document.querySelector('#f-phone').setSelectionRange(99, 99)")
    box.keyboard.press("Backspace")
    box.keyboard.press("Backspace")
    assert val(box) == "(203) 4"
    box.keyboard.press("ArrowLeft")                       # "(203) 4|": before the 4
    box.keyboard.press("Backspace")                       # over the space
    assert val(box) == "(204"


def test_editing_a_main_digit_keeps_the_extension(box):
    box.keyboard.type("2034555555x123")
    box.evaluate("document.querySelector('#f-phone').setSelectionRange(14, 14)")
    box.keyboard.press("Backspace")
    assert val(box) == "(203) 455-555 x123"


def test_deleting_the_first_digit_before_a_one_keeps_the_rest(box):
    box.keyboard.type("9145550123")
    box.evaluate("document.querySelector('#f-phone').setSelectionRange(2, 2)")
    box.keyboard.press("Backspace")
    assert val(box) == "(145) 550-123"
