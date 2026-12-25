"""Two readings of one of our pages: which to use, by evidence and not by engine (sizeup/cloud/secondread.py asks
the two engines and applies the choice).

A reading is weighed, in this order:
    usable     words, not unclear (a loop, noise), not the prompt read back
    real       its location resolves to a confirmed place (the page geocoder, sizeup/geo/pagegeo.py)
    county     it agrees with a county call in the page's time window (Sources.page_agrees)
    heard      a house number and a street both heard (2), some location (1), none (0)
    typed      it says what kind of call
The better one wins; on a tie, Amazon Transcribe's. Two different confirmed addresses with nothing to decide them
(county and heard alike): the first stays, and the card shows the other one too."""

from __future__ import annotations

from dataclasses import dataclass

from sizeup.cad.fuzzy import STREET_SIM, fold, name_sim
from sizeup.cad.sources import place_key, same_place, same_place_halved, street_part

AGREE, KEPT, USED, UNDECIDED = "agree", "kept", "used", "undecided"
OUTCOMES = (AGREE, KEPT, USED, UNDECIDED)


@dataclass
class Reading:
    engine: str                  # "aws" | "gpu-worker" | "station-whisper"
    usable: bool
    location: str = ""           # as the dispatch parser read it
    geo: dict | None = None
    county: bool = False
    typed: bool = False
    county_open: bool = False     # that county call is still open

    @property
    def real(self) -> bool:
        g = self.geo or {}
        return bool(g.get("label")) and g.get("confirmed", True) is not False

    @property
    def heard(self) -> int:
        if not self.location:
            return 0
        k = place_key(self.location)
        return 2 if k is not None and k[0] == "addr" and k[1] else 1

    def key(self) -> tuple:
        return (self.usable, self.real, self.county, self.heard, self.typed)


@dataclass
class Choice:
    second: bool                 # use the second reading's words
    outcome: str                 # OUTCOMES
    why: str                     # one short reason (the transcript's hover)
    on: str = ""                 # what decided for the second: "county", "real", "heard" ...


def same_address(a: Reading, b: Reading) -> bool:
    """One place said by both (or no location in either)."""
    if a.real and b.real:
        x, y = str(a.geo["label"]), str(b.geo["label"])
        return x.lower() == y.lower() or same_place(x, y)
    x, y = a.location.strip(), b.location.strip()
    return x.lower() == y.lower() or bool(x and y and same_place(x, y))


def _name(s: str) -> str:
    """The street's name as said, folded: no house number, no suffix."""
    words = street_part(s).split()[1:]
    return fold("".join(words[:-1] if len(words) > 1 else words))


def _spelled(a: str, b: str) -> bool:
    """One house number and suffix, the street's name spelled another way (letters swapped, split or doubled)."""
    x, y = place_key(a), place_key(b)
    if x is None or y is None or x[0] != "addr" or y[0] != "addr" or x[1] != y[1] or x[2:4] != y[2:4] or x[5] != y[5]:
        return False
    m, n = (_name(s) for s in (a, b))
    swapped = len(m) == len(n) and sorted(m) == sorted(n) and sum(c != d for c, d in zip(m, n)) == 2
    return m == n or swapped or name_sim(m, n) >= STREET_SIM


def another_place(a: Reading, b: Reading) -> bool:
    """The two name places a person must be told apart: not one address, not one house number said twice, not one
    street spelled two ways (two streets the map both has are two streets, however alike)."""
    if same_address(a, b) or same_place_halved(a.location, b.location):
        return False
    return (a.real and b.real) or not _spelled(a.location, b.location)


_DECIDED = ((0, "unclear", "the other was unclear"), (1, "real", "address confirmed"),
            (2, "county", "county call agrees"), (3, "heard", "number and street heard"), (4, "typed", "call type heard"))


def choose(first: Reading, second: Reading) -> Choice:
    who = {"aws": "AWS", "gpu-worker": "GPU", "station-whisper": "station"}
    a, b = first.key(), second.key()
    same = same_address(first, second)
    if not second.usable:
        return Choice(False, KEPT, f"{who.get(second.engine, second.engine)} unclear")
    if not first.usable:
        return Choice(True, USED, f"{who.get(second.engine, second.engine)} used: the first was unclear", "unclear")
    if not same and first.real and second.real and (first.county, first.heard) == (second.county, second.heard):
        return Choice(False, UNDECIDED, "two addresses, first kept")
    if a == b:
        use = second.engine == "aws"
        on, said = "tie", "tie"
    else:
        use = b > a
        i = next(i for i in range(len(a)) if a[i] != b[i])
        _, on, said = _DECIDED[i]
    outcome = AGREE if same else USED if use else KEPT
    name = who.get((second if use else first).engine, "")
    why = f"{name} {'used' if use else 'kept'}: {said}"
    if same:
        why = f"agree, {why}"
    return Choice(use, outcome, why, on if use else "")
