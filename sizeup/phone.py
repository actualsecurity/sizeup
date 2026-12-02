"""One phone-number validator and normaliser, used by every phone field's schema on the server.

North American Numbering Plan: 10 digits, with an optional +1 / 1 prefix; the area code and the exchange start 2-9 (never
0 or 1). An optional extension ("x123", "ext 123", "ext. 123"; 1-6 digits). Stored as E.164 ("+15555550123", with
" x123" after it for an extension), shown as "(555) 555-0123 x123".

    normalize("(555) 555-0123")            -> "+15555550123"
    normalize("1-555-555-0123 ext 45")     -> "+15555550123 x45"
    normalize("")                          -> ""                  (a phone field may be empty)
    normalize("911", short=True)           -> "911"               (only a field that genuinely takes a short code)
    normalize("555-0123")                  -> PhoneError("phone: area code needed ...")
    display("+15555550123")                -> "(555) 555-0123"
    check("junk")                          -> a message; "" when fine (what a stored value is checked with: never dropped)

Fields (docs: the incident's caller phone `phone`): short codes are NOT accepted there, it is a call-back number.
Standard library only.
"""
from __future__ import annotations

import re

SHORT_CODES = frozenset({"911", "211", "311", "411", "511", "611", "711", "811"})
EXT_MAX = 6
_EXT = re.compile(r"\s*(?:extension|ext\.?|x(?=\s*\d))(?![A-Za-z])\s*[:#.-]?\s*(\d+)\s*$", re.I | re.ASCII)
_CANON = re.compile(r"^(\+1[0-9]{10}|[0-9]{3})(?: x([0-9]{1,%d}))?$" % EXT_MAX)
FORMAT = "e.g. (555) 555-0123"


class PhoneError(ValueError):
    """Not a phone number we can store: the message says why, in a few words."""


def normalize(text, *, short: bool = False, ext: bool = True) -> str:
    """The number as stored: E.164 plus an optional " x<ext>"; '' for none. short: a 3-digit service code (911, 211...)
    is taken as it is. PhoneError for anything else."""
    t = str(text or "").strip()
    if not t:
        return ""
    if len(t) > 40:
        raise PhoneError(f"phone: not a number, {FORMAT}")
    extension = ""
    m = _EXT.search(t)
    if m:
        extension, t = m.group(1), t[:m.start()].strip()
        if not ext:
            raise PhoneError("phone: no extension here")
        if len(extension) > EXT_MAX:
            raise PhoneError(f"phone: extension {EXT_MAX} digits at most")
    if re.search(r"[^0-9\s().+-]", t, re.ASCII):
        raise PhoneError(f"phone: digits only, with ( ) - . and x for an extension")
    if "+" in t and not t.startswith("+"):
        raise PhoneError(f"phone: + only at the start, {FORMAT}")
    digits = re.sub(r"[^0-9]", "", t)
    if short and digits in SHORT_CODES and not extension and not t.startswith("+"):
        return digits
    plus = t.startswith("+")
    if plus and not digits.startswith("1"):
        raise PhoneError(f"phone: a US or Canada number, {FORMAT}")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    elif plus and len(digits) != 11:
        raise PhoneError(f"phone: +1 and 10 digits, {FORMAT}")
    if len(digits) == 7:
        raise PhoneError(f"phone: area code needed, {FORMAT}")
    if len(digits) != 10:
        raise PhoneError(f"phone: 10 digits, {FORMAT}")
    if digits[0] in "01":
        raise PhoneError("phone: area code can't start with 0 or 1")
    if digits[3] in "01":
        raise PhoneError("phone: exchange can't start with 0 or 1")
    return f"+1{digits}" + (f" x{extension}" if extension else "")


def display(stored) -> str:
    """A stored number as shown: '(555) 555-0123 x45'. A value that isn't a number (an old one) comes back as it is."""
    s = str(stored or "").strip()
    try:
        n = normalize(s, short=True)
    except PhoneError:
        return s
    m = _CANON.match(n)
    if not m or len(m.group(1)) == 3:
        return n
    d, ext = m.group(1)[2:], m.group(2)
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" + (f" x{ext}" if ext else "")


def check(stored, *, short: bool = False) -> str:
    """'' when a stored value is fine (empty, or a number normalize() takes), else why not. Reads only: it never changes
    a stored value (an old one that fails stays, flagged for the admin)."""
    try:
        normalize(stored, short=short)
    except PhoneError as e:
        return str(e)
    return ""


def same(a, b, *, short: bool = False) -> bool:
    """Two writings of one number (or, when neither is a number, the same text): an edit form sending back what it was
    given is no change, so an old value that fails validation can be left alone."""
    a, b = str(a or "").strip(), str(b or "").strip()
    if a == b:
        return True
    try:
        return normalize(a, short=short) == normalize(b, short=short)
    except PhoneError:
        return False
