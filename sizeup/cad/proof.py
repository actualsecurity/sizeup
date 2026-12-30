"""The proof a heard mayday needs before it alarms (#1664): one alarm word in one model's text is not enough.

Pure: decide() takes plain values and says raise | wait | quiet, with the reason (sizeup/cad/alarms.py asks it, and a
replay over kept transcripts does too). In doubt it raises, marked "not confirmed".

    drill                                       raise   confirmed
    the emergency button near                   raise   confirmed
    alarm words twice in the transmission       raise   confirmed
    alarm words in another transmission         raise   confirmed   (the channel, OTHER_S either side)
    a second model hears alarm words            raise   confirmed
    ... reads as something else (reading())     quiet
    no answer yet, under WAIT_S                 wait
    no answer: 60 Control, a time / ack only    quiet
    no answer: anything else                    raise   NOT confirmed

No second model to ask is "no answer" at once (waited: inf). So is a second text that is neither: short clips are often
wrong in any model, so "it didn't say mayday" alone clears nothing. It must positively read as something else: a time
that fits the clock (a few filler words beside it), an acknowledgement, a status phrase. Empty, garbled or anything
else: no answer. The model that wrote the text reading the clip again is no second answer, for or against."""

from __future__ import annotations

import math
import re
from typing import NamedTuple, Sequence

from sizeup import stt_quality, stt_time
from sizeup.cad import statushints
from sizeup.cad.radios import is_dispatcher

# The whole wait for a second model, from the text's arrival. Measured over 7 days, a clip handed over to its text (p50 /
# p90 / p99): the other model on the same GPU 0.8 / 1.1 / 1.4 s, Amazon Transcribe 4.9 / 7.3 / 27 s (the station's
# whisper is far too slow to be asked). A GPU silent for GPU_WAIT_S (twice its p99) has AWS asked beside it, with the
# rest of the 8.
WAIT_S = 8.0
GPU_WAIT_S = 3.0
OTHER_S = 60.0               # a second transmission with alarm words this near on the channel is proof
BUTTON_NEAR_S = 120.0        # ... and an emergency button this near (the radio's, or any on the channel)

RAISE, WAIT, QUIET = "raise", "wait", "quiet"
RIG, CONSOLE, UNKNOWN = "rig", "console", "unknown"
# the reasons
DRILL, BUTTON, REPEATED, OTHER_TX = "drill", "button", "repeated", "second_transmission"
HEARD, NOT_HEARD, ASKING = "second_model", "second_reads_else", "asking"
ALARM, ELSE, UNCLEAR = "alarm", "else", "unclear"          # what a second text reads as
CONSOLE_BARE, NO_ANSWER, NO_WORDS = "console_time", "no_answer", "no_words"

# what may stand beside the word in a read-back that says nothing: a time, or an acknowledgement
_NUMBERS = frozenset("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                     "sixteen seventeen eighteen nineteen twenty thirty forty fifty oh hundred".split())
_ACKS = frozenset("copy copied roger received ok okay affirmative affirm".split())
FILLER_MAX = 4               # words beside a fitting time ("let me see 1438") that still read as a time said
_AROUND = frozenset("time hours hrs at the is that's it's a am pm 60 control sixty".split())
# words that keep a second text from clearing anything: it may be the same call, misheard
_DISTRESS = re.compile(r"\b(?:may|help|trapped|down|emergency|urgent|lost|missing|fire ?fighter)\b", re.I)


class Verdict(NamedTuple):
    action: str                 # raise | wait | quiet
    reason: str
    confirmed: bool = False     # (raise) with proof; False: the alarm says "not confirmed"


def _matches(words: list[str], keywords) -> list[tuple[int, int, int]]:
    """(first word, last word, mentions) of the alarm phrases in the words, none counted twice."""
    from sizeup.cad.alarms import _match_at, phrase_items
    found = []
    for phrase in keywords:
        items = phrase_items(phrase)
        half = len(items) // 2
        twice = 2 if half and items == items[:half] * 2 else 1          # ("may day may day" says it twice)
        for i in range(len(words)):
            got = _match_at(words, i, items) if items else None
            if got:
                found.append((i, got[-1], twice))
    out, end = [], -1
    for a, b, n in sorted(found, key=lambda m: (m[0], -m[1])):
        if a > end:
            out.append((a, b, n))
            end = b
    return out


def mentions(text: str, keywords: Sequence[str]) -> int:
    """How often the text says an alarm word ("mayday, mayday": 2)."""
    from sizeup.cad.alarms import tokens
    return sum(n for _a, _b, n in _matches([w for w, _s, _e in tokens(text)], keywords))


def hears(text: str, keywords: Sequence[str]) -> bool:
    """A second model's text says an alarm word. Looser than the first: "may day" said once counts."""
    return mentions(text, keywords) > 0 or mentions(text, ["may day"]) > 0


def bare(text: str, keywords: Sequence[str]) -> bool:
    """Beside the alarm word there is nothing but a time or an acknowledgement (and there is one)."""
    from sizeup.cad.alarms import tokens
    words = [w for w, _s, _e in tokens(text)]
    said = {i for a, b, _n in _matches(words, keywords) for i in range(a, b + 1)}
    rest = [w for i, w in enumerate(words) if i not in said]
    core = [w for w in rest if w.isdigit() or w in _NUMBERS or w in _ACKS]
    return bool(core) and all(w.isdigit() or w in _NUMBERS or w in _ACKS or w in _AROUND for w in rest)


def reading(second: str, keywords: Sequence[str], end: float | None = None) -> str:
    """A second model's text: alarm (it heard it) | else (positively something else) | unclear (no answer).
    end: the clip's, for the time said in it (stt_time)."""
    from sizeup.cad.alarms import tokens
    text = str(second or "").strip()
    if not text:
        return UNCLEAR
    if hears(text, keywords):
        return ALARM
    if stt_quality.assess(text) or _DISTRESS.search(text):
        return UNCLEAR
    words = [w for w, _s, _e in tokens(text)]
    said_time = (end is not None and stt_time.check(text, end).result == stt_time.MATCH
                 and sum(not (w.isdigit() or w in _NUMBERS) for w in words) <= FILLER_MAX)
    if said_time or (
            statushints.ACK.search(text) and all(w.isdigit() or w in _NUMBERS or w in _ACKS or w in _AROUND
                                                 for w in words)) or any(rx.search(text) for _i, rx in statushints.PHRASES):
        return ELSE
    return UNCLEAR


def who_said(rig: str, unit: str) -> str:
    """rig (a unit's radio) | console (60 Control's own: every alias a console's, no rig) | unknown."""
    if (rig or "").strip():
        return RIG
    names = [x.strip() for x in (unit or "").split(",") if x.strip()]
    return CONSOLE if names and all(is_dispatcher(n) for n in names) else UNKNOWN


def decide(text: str, keywords: Sequence[str], who: str, button_near: bool = False, others: int = 0,
           second: str | None = None, waited_s: float = 0.0, drill: bool = False, end: float | None = None,
           wait_s: float = WAIT_S) -> Verdict:
    """text: the transmission's, keywords: the alarm phrases, who: rig | console | unknown, others: other
    transmissions with alarm words on the channel within OTHER_S, second: another model's text (None or "": none),
    waited_s: since it was asked (inf: none to ask, or none will answer), end: the clip's end time."""
    n = mentions(text, keywords)
    if not n:
        return Verdict(QUIET, NO_WORDS)
    for yes, reason in ((drill, DRILL), (button_near, BUTTON), (n >= 2, REPEATED), (others > 0, OTHER_TX)):
        if yes:
            return Verdict(RAISE, reason, True)
    if second and second.strip():
        got = reading(second, keywords, end)
        if got != UNCLEAR:
            return Verdict(RAISE, HEARD, True) if got == ALARM else Verdict(QUIET, NOT_HEARD)
        waited_s = math.inf                                          # (answered, with nothing to go on)
    if waited_s < wait_s and not math.isinf(waited_s):
        return Verdict(WAIT, ASKING)
    if who == CONSOLE and n == 1 and bare(text, keywords):
        return Verdict(QUIET, CONSOLE_BARE)
    return Verdict(RAISE, NO_ANSWER)
