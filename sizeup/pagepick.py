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
from sizeup.cad.pagematch import number_fit, one_letter_name, spellings
from sizeup.cad import sources
from sizeup.cad.sources import (_mapped_apart, _same_street, _town, dirs_agree, halved, place_key, same_dirs,
                                same_place, same_place_halved, street_part)
from sizeup.dispatch import highway, near_marker
from sizeup.geo.houserange import same_number

AGREE, KEPT, USED, UNDECIDED = "agree", "kept", "used", "undecided"
SAME, MAYBE, OTHER = "same", "maybe", "other"      # heard_apart's answers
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
    if x is None or y is None or x[0] != "addr" or y[0] != "addr" or x[1] != y[1] or x[3] != y[3] \
            or not same_dirs(x[2:], y[2:]):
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


def _alike(a: tuple, b: tuple) -> bool:
    """(pre, suffix, name, post) twice: one street, or one that speech-to-text could have made of the other: the names
    alike, a suffix or direction missing on a side but never two different ones."""
    if (a[1] and b[1] and a[1] != b[1]) or not dirs_agree(a, b):
        return False
    return bool(spellings(a[2]) & spellings(b[2])) or one_letter_name(a[2], b[2]) \
        or name_sim(" ".join(sorted(a[2])), " ".join(sorted(b[2]))) >= STREET_SIM


def real_address(a: str, geo: dict | None = None) -> bool:
    """A location that is an address and not a scrap of the sentence the parser took for one: a highway position, a
    street with its suffix (or one on the map's lists, with a house number), a corner of such streets, or a place the
    map confirms as an address or corner."""
    if geo and geo.get("confirmed", True) is not False and geo.get("kind") in ("address", "intersection"):
        return True
    if highway(a) is not None:
        return True
    k = place_key(a)
    if k is None or k[0] not in ("addr", "x"):
        return False
    if k[0] == "x":
        return any(street[1] for street in k[1])
    return bool(k[3] or k[1] and any(st[2] == k[4] for rows in sources.STREETS.values() for _, st, _ in rows))


def heard_apart(a: str, b: str, both_mapped: bool = False) -> str:
    """Two real addresses (real_address) heard on two pages: SAME (one place, however written), OTHER (clearly
    another: another town, another street, a house number further off than a digit) or MAYBE (one could be the other
    misheard, or nothing tells: the pages' other evidence decides, sizeup/incidents.py on_page). both_mapped: the map
    has both readings."""
    if a.strip().lower() == b.strip().lower() or same_place(a, b) or same_place_halved(a, b):
        return SAME
    road_a, road_b = highway(a), highway(b)
    if road_a is not None and road_b is not None:
        return MAYBE if near_marker(road_a, road_b) else OTHER
    ta, tb = _town(a), _town(b)
    if ta and tb and ta != tb:
        return OTHER
    x, y = place_key(a), place_key(b)
    if road_a is not None or road_b is not None or x is None or y is None:
        return MAYBE                               # a highway position against a street: nothing tells
    if x[0] == y[0] == "addr":
        if not _alike(x[2:], y[2:]):
            return OTHER
        same_street = _same_street(x[2:], y[2:], (ta or tb,))
        run_together = bool(spellings(x[4]) & spellings(y[4]))      # "Quill Haven" / "Quillhaven": one name
        numbers = [{k[1], (place_key(halved(t) or "") or ("", ""))[1]} - {""} for k, t in ((x, a), (y, b))]
        apart = _mapped_apart(x[2:], y[2:], (ta or tb,))                # "Sample St" / "Sample St N", both mapped
        if same_street and not (x[1] and y[1]) or run_together and numbers[0] & numbers[1] and not apart:
            return SAME                             # one name, one number (either side's may be said twice)
        half = halved(a) or halved(b)
        fit = number_fit(x[1], y[1], (place_key(half) or ("", ""))[1] if half else "")
        if both_mapped and not (same_street or run_together):    # two streets the map both has are two streets
            return OTHER
        return OTHER if fit == "other" else MAYBE
    sides = [[k[2:]] if k[0] == "addr" else list(k[1]) for k in (x, y)]      # a corner against a number, or a corner
    return MAYBE if any(_alike(i, j) for i in sides[0] for j in sides[1]) else OTHER


def alike_other(a: str, b: str, towns: tuple[str, str] = ("", "")) -> bool:
    """Two addresses heard_apart calls OTHER that a mishearing could still have made of one: the same house number, or
    the same street name (another number, suffix or direction), and towns not known to differ (towns: what the map says
    of each, where the words name none). Noted "possibly the same", never joined on it."""
    ta, tb = _town(a) or towns[0].lower(), _town(b) or towns[1].lower()
    if ta and tb and ta != tb:
        return False
    road_a, road_b = highway(a), highway(b)
    if road_a is not None or road_b is not None:
        return road_a is not None and road_b is not None and road_a.route.lower() == road_b.route.lower()
    x, y = place_key(a), place_key(b)
    if x is None or y is None or x[0] != "addr" or y[0] != "addr":
        return False
    return bool(x[1] and y[1] and same_number(x[1], y[1])) or bool(spellings(x[4]) & spellings(y[4]))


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
