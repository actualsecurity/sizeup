"""The proof a heard mayday needs before it alarms (#1664): one alarm word in one model's text is not enough.

Pure: decide() takes plain values and says raise | wait | quiet, with the reason (sizeup/cad/alarms.py asks it, and a
replay over kept transcripts does too). In doubt it raises, marked "not confirmed".

    drill                                       raise   confirmed
    the emergency button near                   raise   confirmed
    alarm words twice in the transmission       raise   confirmed
    alarm words in another transmission         raise   confirmed   (the channel, OTHER_S either side)
    a second model hears alarm words            raise   confirmed
    ... BOTH texts are bare (clears())          quiet
    no answer yet, under WAIT_S                 wait
    no answer (none, or garbled): 60 Control,
      a time / ack only beside the word         quiet
    no answer: anything else                    raise   NOT confirmed

No second model to ask is "no answer" at once (waited: inf). So is any other second text: short noisy clips are often
wrong in any model, so only this clears a single mention (everything not named here alarms):
                       a rig's or an unknown radio               60 Control's console
    the first text     the alarm word, a time that fits and      the alarm word, and nothing but a time that fits,
                       closed filler; never the word alone       an acknowledgement and closed filler
    the second text    a time that fits and closed filler        the same, or a bare acknowledgement (not when the
                                                                 first is the word alone)
An acknowledgement ("copy", "okay", "received") never clears a rig's or an unknown radio, in either text: noise is
easily heard as one. So their "Mayday." with no time beside it always alarms.
Whole text: one word left over and it is not bare. The model that wrote the text reading the clip again is no second
answer, for or against."""

from __future__ import annotations

import math
import re
from typing import NamedTuple, Sequence

from sizeup import stt_quality, stt_time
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
CONSOLE_BARE, NO_ANSWER, NO_WORDS = "console_time", "no_answer", "no_words"

# What may stand beside the word, or a time, in a bare text: these exact phrases, and no other word
_FILLER = ("let me see", "the time is", "time is", "the time", "time", "hours", "hrs", "sixty control", "60 control",
           "control")
_FILLER_CONSOLE = ("at",)        # (from a radio "at 1412" may be a house number)
_ACKS = ("copy", "copied", "received", "roger", "okay", "ok", "affirmative", "affirm", "10-4", "10 4")
_WORD = re.compile(r"\d+(?:[:.,\-]\d+)*|[^\W\d_]+(?:'[^\W\d_]+)*")      # (any script: nothing is skipped over)


class Verdict(NamedTuple):
    action: str                 # raise | wait | quiet
    reason: str
    confirmed: bool = False     # (raise) with proof; False: the alarm says "not confirmed"


def _matches(words: list[str], keywords) -> list[tuple[int, int, int]]:
    """(first word, mentions, the words matched) of the alarm phrases in the words, none counted twice."""
    from sizeup.cad.alarms import _match_at, phrase_items
    found = []
    for phrase in keywords:
        items = phrase_items(phrase)
        half = len(items) // 2
        twice = 2 if half and items == items[:half] * 2 else 1          # ("may day may day" says it twice)
        for i in range(len(words)):
            got = _match_at(words, i, items) if items else None
            if got:
                found.append((i, got[-1], twice, got))
    out, end = [], -1
    for a, b, n, got in sorted(found, key=lambda m: (m[0], -m[1])):
        if a > end:
            out.append((a, n, got))
            end = b
    return out


def mentions(text: str, keywords: Sequence[str]) -> int:
    """How often the text says an alarm word ("mayday, mayday": 2)."""
    from sizeup.cad.alarms import tokens
    return sum(n for _a, n, _got in _matches([w for w, _s, _e in tokens(text)], keywords))


def hears(text: str, keywords: Sequence[str]) -> bool:
    """A second model's text says an alarm word. Looser than the first: "may day" said once counts."""
    return mentions(text, keywords) > 0 or mentions(text, ["may day"]) > 0


def _left(text: str, keywords: Sequence[str], acks: bool) -> tuple[list[str], bool]:
    """The words left once the alarm words, the closed filler and (acks) the acknowledgements are taken out, and whether
    one of those was said."""
    words = _WORD.findall(str(text or "").lower())
    said = {i for _a, _n, got in _matches(words, keywords) for i in got}
    words = [w for i, w in enumerate(words) if i not in said]
    drop = [(p.split(), False) for p in _FILLER + (_FILLER_CONSOLE if acks else ())] + (
        [(p.split(), True) for p in _ACKS] if acks else [])
    drop.sort(key=lambda d: (-len(d[0]), not d[1]))                  # longest first
    left, acked, i = [], False, 0
    while i < len(words):
        hit = next(((p, a) for p, a in drop if words[i:i + len(p)] == p), None)
        if hit is None:
            left.append(words[i])
            i += 1
        else:
            acked = acked or hit[1]
            i += len(hit[0])
    return left, acked


def _time(words: list[str], end: float | None) -> bool:
    """These words are, all of them, one time of day that fits the clock at `end`."""
    if end is None or not words:
        return False
    atoms = [stt_time._atom(w, 0, 0) for w in words]
    if any(a is None for a in atoms):
        return False
    got = stt_time.check(" ".join(words), end)
    return got.result == stt_time.MATCH and int(got.said) in [hhmm for hhmm, _shape in stt_time._parse(atoms)]


def first_bare(text: str, keywords: Sequence[str], who: str, end: float | None = None) -> bool:
    """Beside the alarm word: a time and closed filler (60 Control: or an acknowledgement, or nothing)."""
    left, _acked = _left(text, keywords, acks=who == CONSOLE)
    return _time(left, end) if left else who == CONSOLE


def second_bare(text: str, keywords: Sequence[str], who: str, end: float | None = None) -> bool:
    """A second text that says nothing else happened: a fitting time, or (60 Control) a bare acknowledgement."""
    left, acked = _left(text, keywords, acks=who == CONSOLE)
    return _time(left, end) if left else who == CONSOLE and acked


def clears(first: str, second: str, keywords: Sequence[str], who: str, end: float | None = None) -> bool:
    """The only way a second model's text clears a single mention: both bare. The console's word with nothing beside it
    needs the time from the second: "copy" is no proof against it."""
    left, acked = _left(first, keywords, acks=who == CONSOLE)
    alone = not left and not acked
    return (not hears(second, keywords) and mentions(first, keywords) == 1 and first_bare(first, keywords, who, end)
            and second_bare(second, keywords, who, end)
            and not (alone and not _left(second, keywords, acks=who == CONSOLE)[0]))


def words_of(second: str | None) -> bool:
    """A second text with words to go by (not empty, not garbled)."""
    return bool(str(second or "").strip()) and not stt_quality.assess(str(second))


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
        if hears(second, keywords):
            return Verdict(RAISE, HEARD, True)
        if clears(text, second, keywords, who, end):
            return Verdict(QUIET, NOT_HEARD)
        waited_s = math.inf                                          # (answered, with nothing to go on)
    if waited_s < wait_s and not math.isinf(waited_s):
        return Verdict(WAIT, ASKING)
    left, acked = _left(text, keywords, acks=True)
    if who == CONSOLE and n == 1 and (_time(left, end) if left else acked) and not words_of(second):
        return Verdict(QUIET, CONSOLE_BARE)
    return Verdict(RAISE, NO_ANSWER)
