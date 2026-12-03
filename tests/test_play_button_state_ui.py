"""Play buttons show stop only while their own clip sounds (cad.js playBtn / syncPlayBtns): the aircraft popup's
transmission rows (aircraft.js heardLines) build theirs with playBtn like the radio rows, so two buttons can stand for one
clip. Headless Chromium (skipped where Playwright isn't installed); invented clips and ids."""
import pytest

from tests.test_live_player_ui import Air, open_console, site  # noqa: F401  (fixtures)
from tests.test_reminders_ui import browser  # noqa: F401

MAKE = """() => {
  const box = document.createElement("div");
  box.id = "ac-test";
  for (const id of ["t-a", "t-a", "t-b"]) {          // the popup's row and a radio row for one clip, and another clip
    const b = document.createElement("button");
    b.type = "button"; b.className = "play mini"; b.dataset.id = id;
    Icon.play(b);
    playBtn(b, `/api/audio/${id}.wav`);
    box.append(b);
  }
  document.body.append(box);
}"""


def icons(pg):
    return pg.evaluate("() => [...document.querySelectorAll('#ac-test button')].map(b => b.dataset.icon)")


def test_play_buttons_show_stop_only_while_their_clip_plays(browser, site):  # noqa: F811
    air = Air()
    air.secs.update({"t-a": 0.6, "t-b": 5.0})
    pg = open_console(browser, site, air)
    pg.evaluate(MAKE)
    assert icons(pg) == ["play", "play", "play"]
    btns = pg.locator("#ac-test button")
    btns.nth(0).click()
    pg.wait_for_function("() => document.querySelector('#ac-test button').dataset.icon === 'stop'")
    assert icons(pg) == ["stop", "stop", "play"]          # every button of the playing clip, no other
    pg.wait_for_function("() => [...document.querySelectorAll('#ac-test button')].every(b => b.dataset.icon === 'play')")
    # a second clip takes over: the first returns to play
    btns.nth(2).click()
    pg.wait_for_function("() => document.querySelectorAll('#ac-test button')[2].dataset.icon === 'stop'")
    btns.nth(0).click()
    pg.wait_for_function("() => document.querySelectorAll('#ac-test button')[0].dataset.icon === 'stop'")
    assert icons(pg) == ["stop", "stop", "play"]
    # paused from outside (the live player, a media key)
    pg.evaluate("() => player.pause()")
    pg.wait_for_function("() => [...document.querySelectorAll('#ac-test button')].every(b => b.dataset.icon === 'play')")
    assert not pg.errors
