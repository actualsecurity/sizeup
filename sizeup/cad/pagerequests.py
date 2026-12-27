"""What a page asks departments for, against what the county's event lists (#1444). A mutual aid page's address is often
misread; "<town>, one engine; <town>, your tower ladder" is not, and the county's event carries the same requests from its
first report as requirement codes (department number + kind, "999_Eng") beside its units.

A request is (department, kind): kind engine, ladder (a ladder and a tower ladder are one), rescue, tanker, chief, fast,
or full ("<town> full response": anything of that department). Departments are the county's (data/
westchester_departments.csv), their names as speech-to-text writes them (sizeup/cad/fuzzy.py).

Pure: Sources gathers the incidents and decides (sizeup/cad/sources.py _by_requests)."""

from __future__ import annotations

import re

from sizeup.cad.fuzzy import snap
from sizeup.dispatch import _NOT_ASKING, _NUMWORD, _norm, ASKED

FULL = "full"
# a request code's kind ("999_Eng"); any other ("999_ma") says only that the department was asked
CODE_KINDS = {"eng": "engine", "lad": "ladder", "twl": "ladder", "tl": "ladder", "res": "rescue", "tan": "tanker",
              "tnk": "tanker", "tkr": "tanker", "chf": "chief", "fast": "fast"}
APPARATUS_KINDS = {"E": "engine", "L": "ladder", "TL": "ladder", "R": "rescue", "T": "tanker"}
SAID_KINDS = {"tower ladder": "ladder", "tower": "ladder", "ladder": "ladder", "engine": "engine", "engines": "engine",
              "rescue": "rescue", "tanker": "tanker", "chief": "chief", "fast": "fast", "f a s t": "fast", "rit": "fast"}
# one name for two county departments: either may be meant
BOTH = {"mamaroneck": ("mamaroneck town", "mamaroneck village")}

# never a numbered rig ("engine 99", "rescue forty"): that is a unit's name, not a request
_KIND = (r"(?P<kind>tower ladder|tower|ladder|engines?|rescue|tanker|chief|f a s t|fast|rit)\b"
         rf"(?: compan(?:y|ies)\b)?(?!\s+(?:\d|number\b|no\b|units?\b|{_NUMWORD}\b))"
         r"(?!\s+(?:fire|compartment|smoke|room|block)\b)" + _NOT_ASKING)
# "near": "their", as speech-to-text writes it (only ever right after a department's name)
_DET = (r"(?:(?P<det>your|you re|youre|you are|their|his|one|won|two|1|2|an?|near)"
        r"(?: (?:one|1|first due|1st due|first))? )")
REQUEST = re.compile(rf"\b{_DET}?{_KIND}")
NEEDS_NO_DET = {"tower ladder", "tanker", "f a s t", "fast", "rit"}
# between a department's name and what is asked of it
_LEAD = re.compile(r"(?:\s+(?:fire|department|dept|fd|village))*[\s,.:;]*"
                   r"(?:\b(?:respond(?: with)?|we need|send(?: us)?|requesting)\b[\s,]*)?$")
_AND = re.compile(r"^[\s,]*(?:and )?$")
_FULL = re.compile(r"(?:\s+(?:fire|department|dept|fd))*[\s,.:;]+(?:(?:for )?(?:just )?a )?"
                   r"full (?:(?:department|dept) )?(?:response|assignment|department|dept)\b")


def _join(words) -> str:
    return "".join(words)


class Departments:
    """The county's departments by their names as said."""

    def __init__(self, names):
        from sizeup.cad.scope import dept_key
        keys = {dept_key(n) for n in names} - {""}
        said: dict[str, tuple] = {k: (k,) for k in keys}
        for name, both in BOTH.items():
            if set(both) <= keys:
                said[name] = both
        self.exact = {_join(k.split()): v for k, v in said.items()}
        self.known = [(n, v) for n, v in self.exact.items()]

    def before(self, t: str) -> tuple:
        """The departments the words ending t name (() none): the longest exact name first, else the one name close to
        them."""
        words = re.findall(r"[a-z]+", t[-60:])
        if not words or not t.rstrip().endswith(words[-1]):
            return ()
        for n in (3, 2, 1):
            got = self.exact.get(_join(words[-n:])) if len(words) >= n else None
            if got:
                return got
        for n in (1, 2):
            if len(words) >= n:
                how, got = snap(_join(words[-n:]), self.known)
                if how == "snap":
                    return got
        return ()


def _heard(text: str) -> str:
    t = _norm(text)
    for name, heard in ASKED:                             # our own two, as speech-to-text writes them
        t = re.sub(rf"\b(?:{heard})\b", name.lower(), t)
    return t


def read(text: str, departments: Departments) -> tuple[dict[tuple, None], str]:
    """(every (departments, kind) the words ask for, in order; the words with those requests taken out)."""
    t = _heard(text)
    out: dict[tuple, None] = {}
    spans = []
    last = None                                           # (where it ended, whose)
    for m in REQUEST.finditer(t):
        kind = m.group("kind")
        kind = "engine" if kind == "engines" else kind
        dept = ()
        if m.group("det"):                                # "one rescue from <town>": whatever name stands before it
            frm = re.match(r"(?:\s+compan(?:y|ies))? from (?:the )?((?:[a-z]+ ?){1,3})", t[m.end():])
            words = frm.group(1).split() if frm else []
            for n in (3, 2, 1):
                if not dept and len(words) >= n:
                    dept = departments.before(" ".join(words[:n]))
        if not dept and (m.group("det") or kind in NEEDS_NO_DET):
            head = t[:m.start()]
            dept = departments.before(head[:_LEAD.search(head).start()])
        if not dept and last is not None and _AND.match(t[last[0]:m.start()]):
            dept = last[1]                                # "..., your engine and tower ladder"
        if not dept:
            last = None
            continue
        out[(dept, SAID_KINDS[kind])] = None
        spans.append(m.span())
        last = (m.end(), dept)
    for m in _FULL.finditer(t):
        dept = departments.before(t[:m.start()])
        if dept:
            out[(dept, FULL)] = None
            spans.append(m.span())
    for a, b in sorted(spans, reverse=True):
        t = t[:a] + " , " + t[b:]
    return out, t


def listed(codes, numbers: dict, unit_dept) -> tuple[set, set]:
    """(the (department, kind) pairs a county unit list has, every department on it). numbers: {department number:
    name}; unit_dept(code): whose an apparatus is ('' unknown)."""
    from sizeup.cad.scope import dept_key
    pairs, depts = set(), set()
    for code in codes or ():
        c = re.sub(r"[\s-]+", "", str(code)).upper()
        dept, kind = "", ""
        if m := re.fullmatch(r"(\d{3})_?([A-Z]*)", c):        # a request: "999_ENG", "999FAST"
            dept, kind = numbers.get(m[1], ""), CODE_KINDS.get(m[2].lower(), "")
        elif m := re.fullmatch(r"DPT(\d{3})[A-Z]?", c):
            dept = numbers.get(m[1], "")
        elif m := re.fullmatch(r"(\d{3})\d", c):              # a chief's car
            dept, kind = numbers.get(m[1], ""), "chief"
        elif m := re.fullmatch(r"([A-Z]+)\d+", c):
            if m[1] in APPARATUS_KINDS:
                dept, kind = unit_dept(c), APPARATUS_KINDS[m[1]]
        if not (d := dept_key(dept)):
            continue
        depts.add(d)
        if kind:
            pairs.add((d, kind))
    return pairs, depts


def compare(asked, pairs: set, depts: set) -> tuple[list[str], list[str]]:
    """(the requests the list has, those it hasn't), each as "Sample engine"."""
    got, missing = [], []
    for names, kind in asked:
        have = next((d for d in names if (d in depts if kind == FULL else (d, kind) in pairs)), None)
        said = f"{(have or names[0]).title()} {'full response' if kind == FULL else kind}"
        (got if have else missing).append(said)
    return got, missing
