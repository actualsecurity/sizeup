"""Whether a send to a phone makes a sound, decided when it is made, from two sets of facts and nothing else: what the
phone has actually been given for this call (push_given: recorded only when SNS accepted a send) and what the call is
now (push_alerts). Nothing is decided ahead, so a send that failed or waited is decided again on what is true then.

A phone is told a call is an emergency once, with one loud sound. A send that timed out but arrived is not recorded and
goes out again: two sounds are better than none."""
from __future__ import annotations

from typing import NamedTuple

SILENT, NORMAL, LOUD = 0, 1, 2         # also the levels of a call and of what a phone was given (SILENT: nothing)
HOLD_S = 4 * 3600                      # a mayday not yet All clear sounds to a phone that hasn't heard it until then
RESOUND_S = 600                        # reopened this long after the phone last heard it: it hears it again


class Given(NamedTuple):
    """What one phone has been given for one call."""
    level: int = SILENT                # the loudest it has heard; SILENT: it has nothing of this call
    step: int = 0                      # the latest new thing it heard (a mayday, an airport level, a repeat push)
    sound_at: float = 0.0              # when it last heard a sound
    lost: bool = False                 # it has heard this one's loss (Call.loss)


class Call(NamedTuple):
    """The call as it stands."""
    level: int                         # NORMAL, or LOUD: an emergency
    step: int
    fresh: float                       # when it last became something to hear: made, an emergency, a new step
    reopened: float                    # when it was last opened again, 0: never
    ended: bool
    ttl: float                         # how long after either of those a sound is still news
    held: float = 0.0                  # an open mayday: news until then instead (HOLD_S after it was heard), 0: no
    loss: float = 0.0                  # ended only for want of the aircraft, the first time: since when, 0: no


def sound(given: Given, call: Call, now: float) -> int:
    """SILENT, NORMAL or LOUD for a send made now. SILENT to a phone with nothing of the call: nothing to send."""
    if call.ended and call.loss and given.level and not given.lost and now < call.loss + call.ttl:
        return NORMAL                  # (once, never loud, and only to a phone that had the alert)
    if call.ended or now >= (call.held or max(call.fresh, call.reopened) + call.ttl):
        return SILENT
    if call.level > given.level or call.step > given.step:
        return call.level
    if call.reopened and call.reopened - given.sound_at >= RESOUND_S:
        return call.level
    return SILENT
