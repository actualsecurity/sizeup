"""60 Control's words under a rig's radio ID (#1484): the rig keys up while the console is still talking (a console can
talk over a radio), so the system names the rig and the voice stays the console's. About one clip a month, and wording
that merely sounds like a dispatcher's is nearly always a rig's own, so this is narrow: judge() only reads a whole
transmission that is an ask to units and nothing else. Which rows it is asked about: comms.py Comms._voice_apply."""

from __future__ import annotations

import re
from datetime import datetime

from sizeup.tz import TZ

CONSOLE, UNSURE = "console", "unsure"
# "... receive", "... copy?", "... do you copy", "... did you receive"; "received" only as a question
ASK = re.compile(r"(?:\b(?:(?:did|do)\s+you\s+(?:all\s+)?|you\s+)?\b(?:receive|copy)|"
                 r"\b(?:(?:did|do)\s+you\s+(?:all\s+)?)?received(?=\s*\?))[\s.?!]*$", re.I)
CONTROL = re.compile(r"\b(?:6[\s-]?0(?:'s)?[\s-]+)?(?:control|ctrl)\b|^\s*60\s+to\b", re.I)    # itself, not Engine 60
# the only other words an ask to units may hold
FILLER = frozenset("engine engines ladder ladders tower rescue unit units and all to from also the".split())
CLOCK_MIN = 10              # a 4-digit number this near the clip's own time of day is a time read back, not two units


def _key(code: str) -> str:
    m = re.fullmatch(r"[A-Z]*(\d+)", code)
    return m[1] if m else code


def _split(digits: str, known: set[str]) -> list[str] | None:
    """"919293" -> ["91", "92", "93"] when it splits completely into units' numbers (two digits or more), else None."""
    if not digits:
        return []
    for n in range(len(digits), 1, -1):
        if digits[:n] in known:
            rest = _split(digits[n:], known)
            if rest is not None:
                return [digits[:n], *rest]
    return None


def _is_clock(digits: str, at: float) -> bool:
    if len(digits) != 4 or int(digits[:2]) > 23 or int(digits[2:]) > 59:
        return False
    now = datetime.fromtimestamp(at, TZ)
    off = abs((int(digits[:2]) * 60 + int(digits[2:])) - (now.hour * 60 + now.minute))
    return min(off, 1440 - off) <= CLOCK_MIN


def judge(text: str, rig: str, phrases, at: float) -> str:
    """What a rig's transmission right after 60 Control's is, by its words: CONSOLE (an ask to two or more units other
    than the rig), UNSURE (to exactly one other), "" (the rig's own, as ever). phrases: statushints.Phrases (the units
    the board knows). A chief calling units is always the chief."""
    if not rig or "," in rig or rig.isdigit():
        return ""
    ask = ASK.search(text or "")
    if ask is None:
        return ""
    body = CONTROL.sub(" ", text[:ask.start()])
    named, last, rest = set(), 0, []
    for s, e, code in phrases.named(body):
        rest.append(body[last:s])
        named.add(_key(code))
        last = e
    rest = " ".join([*rest, body[last:]])
    known = {k for k in map(_key, phrases.codes) if k.isdigit() and len(k) > 1}
    for digits in re.findall(r"\d+", rest):
        got = _split(digits, known)
        if got is None or _is_clock(digits, at):
            return ""
        named.update(got)
    if any(w.lower() not in FILLER for w in re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", rest)):
        return ""
    others = len(named - {_key(rig)})
    return CONSOLE if others >= 2 else UNSURE if others else ""
