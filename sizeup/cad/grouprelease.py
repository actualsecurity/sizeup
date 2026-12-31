"""A group release with no unit named (#1613): "all other units back in service", "the remaining units are going to
service". Our units still on their way come off that call. A unit wrongly taken off is worse than one left on.

    words    read(): "all (the) units", "remaining / other units", "all others", "the balance", "everybody else", "the
             rest of the units" and going back, returning, in service, clear, available, 10-8 (or "go on
             service", a mishearing). Three outcomes, the stricter of 60 Control's line and the unit's:
               by itself   the words end their sentence (a time, "received", a name or a repeat may follow), nothing
                           before them there tasks or checks ("make sure", "bring", "leave us"), and no kind of unit
                           ("the rescue") is named but in the names of units we know
               ask         any other of them, "clear" with no service, back or return in its sentence among them
               nothing     a question, a wish or permission still open, "stand by", "not yet", a condition, a negative
                           about it, a need ("send", "respond"), a hold on the units, a mayday, a check of a place or of
                           people ("clear that area", "available please advise", PAR, roll call)
    who      60 Control's own line; or one of our units says it and 60 Control, within CONFIRM_S, repeats it or
             acknowledges that unit by name. An answer within ANSWER_S that is neither (misheard): asked. A unit's word
             with no answer: nothing
    whose    the Fire/EMS channels are shared, and another call is cleared with the same words, so something must tie
             them to ours: a unit of ours on the call said it or is named in it, another department's unit that is on it
             said it, the radio log has that speaker or turn there, or it is that call's own channel. Nothing does:
             asked, where the log has it there only for a street or unit it mentions, or a unit of ours on the call spoke
             on the channel in the minute before; else nothing. A command or department named that isn't the call's:
             nothing. Two calls: asked on each
    keeps    every line on the channel from CONFIRM_S before the words until it acts: an order to continue, proceed
             or come in (orders()) keeps the unit it names; one for anything else ("the rescue", "the aerial") is asked.
             From 60 Control, within CONFIRM_S after it, a continue order or a hold for a unit it took off, named
             cleanly, puts that unit back
    takes    units of ours dispatched or responding, assumed ones too; never one on location or staging, the speaker,
             any unit named in the words or around them (by number where somebody holds, stays or is the "only" one),
             any of a kind named, one a person moved since or just before, one put back after such a release, one that
             said it is responding or on location since. "The balance of <town>", "all <town> units": those
             towns' only (another department's: nothing, and no confirmation). Another department's
             units outside our lists: untouched, as by any radio release
    asked    "All other units back: release E61, E62?" (the "release?" step of mareturn.py) instead, when not sure: the
             words (above), two calls, a number that is no unit on the call, not the call's own channel, another call
             just opened with no unit of ours yet, the words came from a radio nobody knows, "yourself" with nobody known
             to be meant, or a line just before keeps or needs someone and names nobody. One open question per call
    back on  within BACK_S of it, a unit that says responding or on location (not to quarters) goes back on; so does the
             speaker, when its own words are read after 60 Control's; so does every one, when 60 Control takes the words
             back within CONFIRM_S (a bare "correction, disregard", or "all units continue in" / "responding" / "to the
             scene"), and a later release may take those off again, as it may the ones put back by an order or a hold.
             Neither, from a sentence that also says service, quarters, available, returning or clear, or names another
             command, department or town
             From a card folded into another since, it goes on the card that was kept

Only in 60 Control mode, on a tracked call: each unit its own step with its undo, as every other release
(autorelease.py).
"""

from __future__ import annotations

import json
import re

from sizeup import sourcekeys, stt_correct
from sizeup.cad.fulldept import _MISHEARD
from sizeup.cad.opchannel import WHY as OPCHANNEL, _key
from sizeup.cad.statushints import URGENT
from sizeup.cad.store import PERSON, CadError

CONFIRM_S = 60.0                 # 60 Control confirms a unit's words within this (or takes its own back)
ANSWER_S = 20.0                  # its misheard answer, within this, is asked about
BACK_S = 300.0                   # a unit saying it again this long after the release goes back on
SINCE_S = 600.0                  # how long after the words a unit's "responding" is looked for
ASK_AGAIN_S = 120.0              # the same words repeated: one question
ASSIGN_WINDOW_S = 1200.0         # a call opened this recently with no unit yet (automode.ASSIGN_WINDOW_S)
PERSON_S = 60.0                  # a person's change to a unit this long before the words: it stays
REF = "group:"
TAKEN = "60 Control correction · auto"      # who undid what a correction put back: never a person's
_WHYS = ("unit", "dispatcher", "manual", "fireground", "airport", OPCHANNEL)   # a radio-log link that ties (not a mention)
TEXT_MAX = 400
_UNITS = r"(?:units|companies|apparatus)"
_BALANCE = (r"(?:the\s+)?balance(?:\s+of(?:\s+the)?(?:\s+(?!(?:can|may|is|are|go|going|back|return\w*|in|available|clear|"
            r"and)(?![\w']))[\w'-]+){1,3}?)?")
_ONE_SUBJ = (rf"(?:all\s+(?:of\s+)?(?:(?:the|your)\s+)?(?:(?:remaining|other)\s+)?{_UNITS}|(?:the\s+|your\s+)?"
             rf"(?:remaining|other)\s+{_UNITS}|all\s+(?:the\s+)?others|every(?:one|body)\s+else|"
             rf"(?:all\s+(?:of\s+)?)?(?:the\s+)?rest\s+of\s+(?:the\s+)?{_UNITS}|{_BALANCE})(?![\w'])")
_SUBJ = rf"{_ONE_SUBJ}(?:\s+and\s+{_ONE_SUBJ})*"
_LINK = r"(?:[\s,]+(?:are|is|can|may|all|now|please|you|also|just|be|to\s+be|going\s+to(?=\s+(?:go|return|head|get|be)\s)))*[\s,]+"
_SERVICE = r"[\s-]+(?:the\s+)?(?:service|quarters)(?![\w']|[\s-]+area)"
_TO = rf"(?:in|into|to){_SERVICE}"
# (after it, a place or a task: "return to 12 ...", "clear the building", "go back inside", "in service in 10 minutes")
# ("on service": "in service" misheard; only after go or back, never "on scene" or "on the air")
_ON_SERVICE = r"(?:go(?:ing)?(?:\s+back)?|back)\s+on\s+service(?![\w']|\s+area)"
_ACT = (rf"(?:{_ON_SERVICE}|(?:go(?:ing)?|head(?:ing)?)\s+back(?:\s+{_TO})?|(?:go(?:ing)?|head(?:ing)?)\s+{_TO}|"
        rf"(?:get|be)\s+back\s+{_TO}|(?:return(?:ing|ed)?|released)(?:\s+{_TO})?|(?:back\s+)?{_TO}|"
        r"(?:10|ten)[\s-]?(?:8|eight)|(?:back\s+)?(?:available|clear))(?![\w'])"
        r"(?!\s+(?:to|into|in|inside|up|down|the|of|out|from|a|an|on)(?![\w']))")
_CORE = re.compile(rf"(?<![\w'@])(?:(?:return|release)\s+{_SUBJ}(?![\w'])(?:[\s,]+{_ACT})?|"
                   rf"you\s+(?:can|may)\s+(?:have|send)\s+{_SUBJ}{_LINK}{_ACT}|{_SUBJ}{_LINK}{_ACT})", re.I)
_CLAUSE = re.compile(r"[.;!,:](?!\d)")
_SENTENCE = re.compile(r"[.;!](?!\d)")


def _words_re(p: str) -> re.Pattern:
    return re.compile(rf"(?<![\w'])(?:{p})(?![\w'])", re.I)


# what, anywhere in the transmission beside the words, holds them back
_DENY = _words_re(r"(?:can|may|could|should|shall)\s+(?:we|i)|do\s+you\s+(?:want|need)|would\s+you|should|want\w*|wanna|"
                  r"(?:would|we'd|i'd)\s+like|request\w*|looking\s+to|confirm|stand(?:ing)?[\s-]?by|not\s+yet|once|"
                  r"when(?:ever)?|if|until|till|after|unless|before|upon|as\s+soon|need\w*|send\w*|start\w*|respond\w*|"
                  r"evacuat\w*|disregard|correction|cancel\s+that|except|all\s+but")
# a hold on the units themselves (@: a unit of ours, ~: the words): "hold all units", "the balance stays"
_HOLDS = re.compile(
    r"(?<![\w'])(?<!reset and )(?:hold|holding|holds|keep|keeping)\s+(?:up\s+)?(?:all(?![\w'])|the\s+(?:remaining|other|"
    r"balance|rest)(?![\w'])|(?:remaining|other|everybody|everyone|units|companies)(?![\w'])|~)|"
    r"(?<![\w'])(?:hold|hang)\s+(?:that|it|off|up|on(?!\s+(?:with|scene|location)))(?![\w'])|"
    r"(?:(?<![\w'])(?:all\s+(?:the\s+)?(?:(?:other|remaining)\s+)?units|every(?:body|one)(?:\s+else)?|all\s+others|the\s+(?:balance|rest))|~)\s*"
    r"(?:(?:please|are|to)\s+)*(?:hold|stay|remain|wait)\w*", re.I)
_HARMLESS = _words_re(r"(?:no|negative)\s+(?:readings?|fire|smoke|hazard|problem|emergency|injuries|extension)")
_NOT = re.compile(r"(?<![\w'])(?:not|no|never|negative|unable|cannot)(?![\w'])|n't(?![\w'])", re.I)
_ABOUT = re.compile(r"~|(?<![\w'])(?:service|return\w*|back|releas\w*|units?|companies|quarters|go|clear)(?![\w'])", re.I)
_REFUSAL = re.compile(r"(?:(?:@|copy|that'?s|60|sixty|control)\s+)*(?:no|negative|not)(?:\s+(?:@|sir|chief|control))*", re.I)
_ASKING = re.compile(r"(?:(?:@|copy|okay|ok|and|so|60|sixty|control|command|chief)[\s,]+)*(?:are|is|did|do|does|have|has|can|"
                     r"could|would|will|was|were|may|shall|any|what|who|how|why|where)(?![\w'])", re.I)
_STAYS = _words_re(r"hold\w*|stay\w*|remain\w*|wait\w*|handl\w+|keep\w*|only")
_LADDERS = ("ladder", "tower")          # one kind
_KINDS = {"engine": ("engine",), "ladder": _LADDERS, "tower": _LADDERS, "truck": _LADDERS, "rescue": ("rescue",),
          "squad": ("squad",), "chief": ("chief",)}
_KIND = r"(?:tower\s+ladder|engine|ladder|tower|truck|rescue|squad|chief)"
_KIND_SAID = re.compile(r"(?<![\w'])(engine|ladder|tower|truck|rescue|squad|chief)s?(?![\w'])", re.I)     # not in a name
_NUMBER_WORD = (r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|"
                r"seventy|eighty|ninety)")
_KIND_NUMBER = re.compile(rf"(?<![\w'])({_KIND})(?:\s+|-)?(\d{{1,4}}(?:\s\d\d(?![\d:]))?|{_NUMBER_WORD}(?![\w']))", re.I)
_TOWNS = ("port chester", "rye brook")
_COMMAND = re.compile(r"((?:[\w'@-]+\s+)?[\w'@-]+)\s+(?:command(?![\w'])(?!\s+post)|fd(?![\w'])|fire\s+department)", re.I)
_NO_NAME = frozenset("@ a an the to from your our per and of on at in with has have is are was were be will we i we're we've "
                     "i'll i'm copy control sixty okay ok so also then received roger incident new no all units fire chief "
                     "engine ladder tower truck rescue squad establishing established assuming assume terminating terminate "
                     "terminated transferring transfer taking take took".split())
_BALANCE_OF = re.compile(r"(?<![\w'])balance\s+of\s+(?:the\s+)?([\w'-]+(?:\s+(?:chester|brook))?)", re.I)
_ACK = _words_re(r"copy|copies|copied|received|roger|10-4|ten-four|affirmative")
_FILL = re.compile(r"(?:(?:okay|ok|copy|copies|copied|received|roger|10-4|ten-four|affirmative|thank\s+you|thanks|"
                   r"(?:(?:60|sixty)\s+)?control|sixty|60|@|at|[012]?\d:?[0-5]\d)(?![\w'])[\s-]*)*+", re.I)
# said around it: somebody is kept or needed, or it is put off or taken back
_KEEPS = re.compile(r"\?|(?<![\w'])(?:remain(?!ing\s+(?:units|companies|apparatus))\w*|stay\w*|hold\w*|need\w*|keep\w*|"
                    r"wait\w*|stand(?:ing)?[\s-]?by|except|disregard|correction|negative(?!\s+readings)|not\s+yet)(?![\w'])",
                    re.I)
# (the alarm that holds is no unit holding)
_ALARM = re.compile(r"(?<![\w'])(?:alarm|system|panel)\s+(?:(?:is|has|been)\s+)*(?:reset\s+and\s+)?holding(?![\w'])", re.I)
_UNFILL = r"(?:(?:okay|ok|copy|received|roger|10-4|and|(?:(?:60|sixty)\s+)?control|sixty|60)(?![\w'])[\s-]*)"
_GO_ON = (r"(?:(?:all|other|remaining|the)\s+)*units\s+(?:are\s+)?(?:to\s+)?(?:continu(?:e|ing)|respond(?:ing)?)"
          r"(?:\s+(?:in|responding))?")
_RETRACT = rf"(?:disregard(?:\s+(?:that|my))?(?:\s+last)?|correction|cancel\s+that|{_GO_ON})"
_BARE = re.compile(rf"{_UNFILL}*+(?:{_RETRACT}(?![\w'])[\s-]*)?{_UNFILL}*+", re.I)
_ABOUT_IT = _words_re(rf"disregard|correction|cancel\s+that|{_GO_ON}")
# 60 Control's "all units continue in": the release taken back (the units the subject, nothing else in the clause)
_ALL_ON = re.compile(r"(?:^|[.;!,:])\s*(?:(?:okay|ok|copy|and|also|(?:(?:60|sixty)\s+)?control|sixty)[\s-]+)*"
                     r"(?:(?:all|the|other|remaining)\s+)*units[\s,]+(?:(?:are|can|may|will|should)\s+)?(?:to\s+)?continu(?:e|ing)"
                     r"(?:\s+(?:in|responding|(?:in\s+)?(?:in)?to\s+the\s+scene))?(?=\s*(?:$|[.;!,:]))", re.I)
# a sentence that says one of these keeps and takes back nothing
_GOING = _words_re(r"service|(?:head)?quarters|hq|available|return\w*|clear\w*")
# an order to come on (not "continue to ventilate", "continue overhauling")
_ORDER = _words_re(r"continu(?:e|es|ed|ing)(?!\s+(?:to\s+(?!the\s+scene|respond|come)\w|(?!responding|coming)\w+ing(?![\w'])))|"
                   r"proceed(?:s|ing)?|come\s+in|keep\s+coming|(?:in)?to\s+the\s+scene")
# a continue order or a hold, for the units named right before it (or "hold @")
_GROUP = r"(?:@(?:[\s,]|&|and(?![\w']))*+)+"
_KEEP_ON = re.compile(rf"{_GROUP}(?:(?:received|copy|to|can|may|is|are|should|will|just|please|now|also|you|have)(?![\w'])[\s,]*)*"
                      rf"(?:(?:{_ORDER.pattern})|(?:hold|stay|remain)\w*)(?!\s+to(?![\w'])(?!\s+the\s+scene))|"
                      rf"(?<![\w'])(?:hold|keep)\w*\s+{_GROUP}", re.I)
# whom an order is for: our units and bare numbers right before it
_FOR = re.compile(r"(?:(?<![\w:])(?:@|\d{1,3})(?![\w:])(?:\s*(?:,|and|&))?\s*)+"
                  r"(?:(?:[\s,:-]|(?:to|can|may|is|are|should|will|just|please|now|also)(?![\w']))*+)$", re.I)
_ONES = dict(zip("one two three four five six seven eight nine".split(), range(1, 10)))
_TEENS = dict(zip("ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(10, 20)))
_TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
_SPOKEN = re.compile(rf"(?<![\w'])(?:({'|'.join(_TENS)})(?:[\s-]+({'|'.join(_ONES)}))?|({'|'.join({**_TEENS, **_ONES})}))(?![\w'])",
                     re.I)
_HOME = _words_re(r"(?:head)?quarters|hq|(?:fire\s?)?house|station|barn|base")


def _masked(text: str, named) -> str:
    """The text with each unit of ours named as "@"."""
    out, last = [], 0
    for a, b, _ in named:
        out += [text[last:a], "@"]
        last = b
    return "".join([*out, text[last:]])


def taken_back(text: str, phrases, foreign=None) -> bool:
    """Words about the release itself: "all units continue in", or nothing but a correction. A "correction" or
    "disregard" to somebody, or with anything else of its own, is about something else. foreign(sentence): it names
    another town."""
    for sentence in _SENTENCE.split(" ".join(str(text or "").split())):
        if _ALL_ON.search(sentence) and not _GOING.search(sentence) and not (foreign and foreign(sentence)) \
                and not _KIND_NUMBER.search(_masked(sentence, phrases.named(sentence))):
            return True
    return bool(_ABOUT_IT.search(text)) and all(_BARE.fullmatch(c) for c in _clauses(text))


def _digits(text: str) -> str:
    """Spoken numbers as digits ("sixty one": 61); 60 Control's name left out."""
    text = re.sub(r"(?<![\w'])(?:60|sixty)\s+control(?![\w'])", "control", text, flags=re.I)
    return _SPOKEN.sub(lambda m: str(_TENS[m[1].lower()] + _ONES.get((m[2] or "").lower(), 0)) if m[1]
                       else str({**_TEENS, **_ONES}[m[3].lower()]), text)


def orders(text: str, phrases) -> tuple[set[str], set[str], set[str], bool]:
    """The sentences ordering a unit to come on: (our units named in them, the bare
    numbers there, the kinds said but in a unit's name, whether one is for somebody we can't tell)."""
    codes: set[str] = set()
    numbers: set[str] = set()
    kinds: set[str] = set()
    unknown = False
    for sentence in _SENTENCE.split(" ".join(str(text or "").split())):
        named = phrases.named(sentence)
        masked = _digits(_masked(sentence, named))
        found = list(_ORDER.finditer(masked))
        if not found:
            continue
        codes |= {c for _, _, c in named}
        numbers |= set(re.findall(r"(?<![\w:])\d{1,3}(?![\w:])", masked))
        kinds |= {k for word in _KIND_SAID.findall(masked) for k in _KINDS[word.lower()]}
        unknown = unknown or any(not _FOR.search(masked[:m.start()]) for m in found)
    return codes, numbers, kinds, unknown


def _clauses(masked: str) -> list[str]:
    return [c.strip(" -") for c in _CLAUSE.split(masked) if c.strip(" -")]


def held_back(masked: str) -> bool:
    """A question, a wish, a condition, a need, a refusal or a hold on the units (~ stands for the words)."""
    if "?" in masked or URGENT.search(masked) or _DENY.search(masked):
        return True
    for c in _clauses(_HARMLESS.sub(" ", masked)):
        if _HOLDS.search(c) or _REFUSAL.fullmatch(c) or (_NOT.search(c) and _ABOUT.search(c)) \
                or ("~" in c and _ASKING.match(c)):
            return True
    return False


# a check of a place or of people: nobody is sent back
_CHECK = _words_re(r"par|roll\s+call|make\s+sure|(?:get|account\s+for|check\s+on)\s+(?:all|everybody|everyone)|"
                   r"clear\s+(?:of\s+)?(?:that|the|this|those)|(?:available|clear)[\s,]+(?:please\s+)?advise|"
                   r"available\s+for|(?:in|on)\s+service\s+(?:(?:at|on)\s+(?:the\s+)?(?:scene|location)|here|and\s+(?:are\s+)?working)")
# before the words, in their sentence: somebody is tasked or checked
_TASK = _words_re(r"bring|send|leave|keep|get|tell|ask|advise|confirm|verify|ensure|count|check(?:ing)?|let|take|continue|"
                  r"(?<!we )have(?!\s+(?:no|negative|a)(?![\w']))")
_NUMBER = rf"(?:\d{{1,4}}(?::\d\d)?|{_NUMBER_WORD}(?:[\s-]+{_NUMBER_WORD})*+)"
# what may follow the words in their sentence (@: a unit of ours, ~: the words again)
_TAIL = re.compile(rf"(?:[\s,:-]|(?:(?:(?:60|sixty)\s+)?control|{_NUMBER}|to|hours?|hundred|at\s+this\s+time|at(?=\s+(?:\d|{_NUMBER_WORD}(?![\w'])))|now|received|copy|copies|"
                   r"roger|thank\s+you|thanks|please|okay|ok|and|@|~)(?![\w']))*+", re.I)


# our two towns as speech-to-text writes them (fulldept.py's forms), and hyphenated ("Port-Chester")
_OUR_TOWN = [(name, re.compile(rf"(?<![\w'])(?:{f'{name}|{heard}'.replace(' ', r'[\s-]+')})(?![\w'])", re.I))
             for name, heard in _MISHEARD]


def _spelled(text: str) -> str:
    """The text with our towns spelled right: a misheard one is never another town."""
    for name, rx in _OUR_TOWN:
        text = rx.sub(name, text)
    return text


def town_names(lists=None) -> dict[str, str]:
    """Each way a town is said -> the town (lists: the data file's towns; without, our two)."""
    out = {t: t for t in _TOWNS}
    if lists is not None:
        out |= {town.lower(): town.lower() for town in lists.geo_town_order}
        out |= {alias: town.lower() for alias, town in lists.geo_town_aliases.items()}
    return out


def _untown(text: str, towns: dict[str, str]) -> tuple[str, set[str]]:
    """("all <town> <town> units" as "all units", the towns said there)."""
    said: set[str] = set()
    if not towns:
        return text, said
    any_town = rf"(?<![\w'])(?:{'|'.join(map(re.escape, sorted(towns, key=len, reverse=True)))})(?![\w'])"

    def cut(m: re.Match) -> str:
        said.update(towns[x.lower()] for x in re.findall(any_town, m[2], re.I))
        return m[1]
    return re.sub(rf"(?<![\w'])((?:all(?:\s+of)?|other|remaining)(?:\s+(?:the|your|other|remaining))*+\s+)"
                  rf"((?:{any_town}(?:[\s,]|&|and(?![\w']))*+)+)(?={_UNITS}(?![\w']))", cut, text, flags=re.I), said


def read(text: str, phrases, towns: dict[str, str] | None = None) -> tuple[str | None, str]:
    """(None, ""): no such words. ("no" | "ask" | "go", the sentence they are in): nothing, a question, by itself
    (phrases: statushints.Phrases, for our units' names; towns: town_names())."""
    heard = " ".join(str(text or "").split())
    text, said_of = _untown(_spelled(heard), town_names() if towns is None else towns)
    masked = _masked(text, phrases.named(text))
    if not _CORE.search(masked):     # ("all units clear the channel": a check all the same, and it counts against)
        check = _CHECK.search(text) and re.search(_SUBJ, masked, re.I)
        return ("no", text[:120]) if check else (None, "")
    if said_of and not said_of & set(_TOWNS):
        return "no", heard[:120]                         # another department's units: nobody of ours, no confirmation
    words = _CORE.sub(" ~ ", masked)
    core = _CORE.search(text)                            # the sentence it is in, as heard
    said = heard
    if core is not None:
        n = len(_SENTENCE.findall(text[:core.start()]))  # (no town name ends a sentence: the same one as heard)
        ends = [0, *(e.end() for e in _SENTENCE.finditer(heard)), len(heard)]
        said = heard[ends[n]:ends[min(n + 1, len(ends) - 1)]].strip()
    said = said[:120]
    if len(text) > TEXT_MAX or held_back(words) or _CHECK.search(text):
        return "no", said
    if _KIND_SAID.search(masked):
        return "ask", said
    for sentence in _SENTENCE.split(masked):             # "clear" alone may be a check of a place
        found = _CORE.search(sentence)
        if found and re.search(r"\bclear\b", found[0], re.I) and not re.search(r"\b(?:service|back|return\w*)\b", sentence, re.I):
            return "ask", said
    for sentence in _SENTENCE.split(words):
        head, found, tail = sentence.partition("~")
        if found and (_TASK.search(head) or not _TAIL.fullmatch(tail)):
            return "ask", said
    return "go", said


def group_words(text: str, phrases, towns: dict[str, str] | None = None) -> str:
    """The sentence sending every other unit back, to be acted or asked on, else ""."""
    outcome, said = read(text, phrases, towns)
    return said if outcome in ("ask", "go") else ""


def _family(kind: str) -> str:
    return kind.split()[-1].lower()                      # "tower ladder": ladder


def _split(digits: str, numbers: set[str]) -> set[str]:
    """The unit numbers that digits run together are made of ("270": 2 and 70), from every way they split."""
    out: set[str] = set()

    def walk(i: int, parts: list[str]) -> None:
        if i == len(digits):
            if len(parts) > 1:
                out.update(parts)
            return
        for j in range(i + 1, len(digits) + 1):
            if digits[i:j] in numbers:
                walk(j, [*parts, digits[i:j]])
    walk(0, [])
    return out


def kept(text: str, phrases, towns: dict[str, str] | None = None) -> set[str]:
    """Whom the words keep, beside the units they name: a kind of unit said but in a known unit's name ("kind:rescue");
    where somebody holds, stays, waits or is the "only" one, a bare number ("#70") or a kind with its number
    ("said:engine:71", looked for on the call: GroupRelease.unclear); "the balance of <town>", "all <town> units"
    ("only:<town>", each town named; "only:" for another town's alone)."""
    text, said_of = _untown(_spelled(" ".join(str(text or "").split())), town_names() if towns is None else towns)
    masked = _CORE.sub(" ~ ", _masked(text, phrases.named(text)))
    out = {f"kind:{k}" for word in _KIND_SAID.findall(_masked(text, phrases.named(text))) for k in _KINDS[word.lower()]}
    for heard in _SENTENCE.split(_CORE.sub(" ~ ", text)):       # as heard: the numbers of units named, too
        if _STAYS.search(_ALARM.sub(" ", heard)):
            out |= {f"said:{_family(k)}:{n.replace(' ', '').lower()}" for k, n in _KIND_NUMBER.findall(heard)}
    for sentence in _SENTENCE.split(masked):
        if _STAYS.search(_ALARM.sub(" ", sentence)):
            out |= {f"#{n}" for n in re.findall(r"(?<![\w:])\d{1,3}(?![\w:])", sentence)}
    for m in _BALANCE_OF.finditer(text):
        town = " ".join(m[1].lower().split())
        if not re.fullmatch(r"units?|companies|apparatus|assignment|alarm|department", town):
            out.add(f"only:{town if town in _TOWNS else ''}")
    if said_of:
        out |= {f"only:{t}" for t in said_of & set(_TOWNS)} or {"only:"}
    return out


class GroupRelease:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock
        with self.store.lock:
            self.store.db.executescript("""
CREATE TABLE IF NOT EXISTS auto_group (        -- each time the words were acted on or asked about, once per call
  incident_id INTEGER NOT NULL,
  ref TEXT NOT NULL,                             -- group:<the transmission of 60 Control's>
  keep TEXT NOT NULL DEFAULT '[]',               -- unit codes it never takes off (joined by ref: calls get folded)
  at REAL NOT NULL,                              -- when it was said
  PRIMARY KEY (incident_id, ref)
);
""")

    # -- heard ---------------------------------------------------------------------------------------------------------

    def _text(self, t: dict) -> str:
        return stt_correct.shown_text(t)

    def _read(self, t: dict) -> tuple[str | None, str]:
        return read(self._text(t), self.cad.hints.phrases, town_names(self.store.lists))

    def _named(self, t: dict) -> set[str]:
        return {c for _, _, c in self.cad.hints.phrases.named(self._text(t))}

    @staticmethod
    def _rigs(t: dict) -> list[str]:
        return [r.strip() for r in (t["rig"] or "").split(",") if r.strip()]

    def _speaker(self, t: dict) -> str:
        """The unit of ours talking: its radio, else the one that says it is calling."""
        P, rigs = self.cad.hints.phrases, self._rigs(t)
        if rigs:
            return rigs[0] if len(rigs) == 1 and rigs[0] in P.codes else ""
        return P.caller(self._text(t))

    def _around(self, t: dict, lo: float, hi: float) -> list[dict]:
        """The other transmissions on its channel then."""
        col = "talkgroup" if t["talkgroup"] is not None else "channel"
        return [r for r in self.store.q(f"SELECT * FROM radio_traffic WHERE {col} = ? AND start >= ? AND start <= ? AND id "
                                        "!= ? ORDER BY start", (t[col], lo, hi, t["id"]))
                if not r["voice"] and not sourcekeys.is_context(r) and (r["text"] or "").strip()]

    def on_radio(self, tid: str) -> None:
        """A transcript, in 60 Control mode, under AutoDispatch's lock."""
        hints = self.cad.hints
        hints._refresh()
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (tid,))
        if not hints.cfg.enabled or t is None or t["voice"] or sourcekeys.is_context(t) or not (t["text"] or "").strip() \
                or self.clock() - t["start"] >= hints.cfg.expire_s:
            return
        self._kept_after(t)
        if t["dispatcher"]:
            self._taken_back(t)
            self._control(t)
            return
        self._back_on(t)
        if self._read(t)[0]:                             # read after 60 Control's answer to it
            for r in self._around(t, t["start"], t["start"] + CONFIRM_S):
                if r["dispatcher"]:
                    self._control(r)

    def _control(self, t: dict) -> None:
        """60 Control's words: its own group release, or its answer to a unit's."""
        P = self.cad.hints.phrases
        text = self._text(t)
        earlier = self._around(t, t["start"] - CONFIRM_S, t["start"])
        units = [r for r in earlier if not r["dispatcher"] and self._read(r)[0]]
        (outcome, said), ask = self._read(t), False
        if outcome is None:
            r, ask = self._answered(t, earlier, units)
            if r is None:
                return
            said = self._read(r)[1]
        outcomes = {outcome, *(self._read(r)[0] for r in units)}
        if "no" in outcomes:
            return                                       # the stricter of 60 Control's line and the unit's
        if any(r["dispatcher"] and taken_back(self._text(r), P, self._foreign)
               for r in self._around(t, t["start"], t["start"] + CONFIRM_S)):
            return                                       # taken back before this was read
        keep = {who for r in units if (who := self._speaker(r))}
        limits = []                                      # the towns each line holds the release to
        for r in [t, *units]:
            of = kept(self._text(r), P, town_names(self.store.lists))
            keep |= self._named(r) | of
            limits += [only] if (only := {k for k in of if k.startswith("only:")}) else []
        if limits:                                       # lines that differ: the towns all of them name
            keep = {k for k in keep if not k.startswith("only:")} | (set.intersection(*limits) or {"only:"})
        # said by a radio nobody knows: it may be one of ours still shown on its way, and nothing keeps it
        doubt = ask or "ask" in outcomes or any(not self._speaker(r) and len(self._rigs(r)) != 1 for r in units)
        for r in units:
            if "yourself" in self._text(r).lower():
                partners = {who for x in self._around(r, r["start"] - CONFIRM_S, r["start"])
                            if (who := self._speaker(x)) and who != self._speaker(r)}
                keep |= partners
                doubt = doubt or not (partners or self._named(r))
        # every line from before the first of the words until now
        lines = self._around(t, min([t["start"], *(r["start"] for r in units)]) - CONFIRM_S, t["start"] + CONFIRM_S)
        first = min([t["start"], *(r["start"] for r in units)])
        lines = [r for r in lines if not (r["start"] < first and self._took_back(r))]
        for r in lines:
            x = _ALARM.sub(" ", self._text(r))
            if r not in units and _KEEPS.search(x):
                names = self._named(r) | kept(x, P, {})  # (a town there is whom they keep, not a limit)
                keep |= names                            # (a kind alone doesn't say who)
                doubt = doubt or not {n for n in names if not n.startswith("kind:")}
        self._apply(t, said, keep, earlier, units, doubt, lines)

    def _answered(self, t: dict, earlier: list[dict], units: list[dict]) -> tuple[dict | None, bool]:
        """(the unit's words 60 Control's line answers, only to be asked about); (None, False): none."""
        P, text = self.cad.hints.phrases, self._text(t)
        if not units or held_back(_masked(text, P.named(text))):
            return None, False
        ack = bool(_ACK.search(text)) and all(_FILL.fullmatch(c) for c in _clauses(_masked(text, P.named(text))))
        named = self._named(t)
        r = next((r for r in reversed(units) if ack and self._speaker(r) in named - {""}), None)
        ask = r is None
        if ask:                                          # no clear confirmation: the first answer, soon after
            r = units[-1]
            if t["start"] - r["start"] > ANSWER_S or (ack and named) \
                    or any(x["dispatcher"] and x["start"] > r["start"] for x in earlier):
                return None, False
        who = self._speaker(r)
        for x in earlier:
            if x["start"] > r["start"] and (_KEEPS.search(self._text(x))
                                            or (who and not x["dispatcher"] and self._speaker(x) == who)):
                return None, False                       # taken back, put off, or the unit has said more since
        return r, ask

    def _took_back(self, t: dict) -> bool:
        """60 Control's line was about an earlier release of these words, not about what is said after it."""
        return bool(t["dispatcher"]) and taken_back(self._text(t), self.cad.hints.phrases, self._foreign) and self.store.one(
            "SELECT 1 AS x FROM auto_group WHERE at >= ? AND at < ?", (t["start"] - CONFIRM_S, t["start"])) is not None

    def _taken_back(self, t: dict) -> None:
        """60 Control takes its words back: what they took off goes back on, their question goes."""
        text = self._text(t)
        if not taken_back(text, self.cad.hints.phrases, self._foreign):
            return
        col = "talkgroup" if t["talkgroup"] is not None else "channel"
        for g in self.store.q(f"SELECT DISTINCT g.ref, g.incident_id FROM auto_group g JOIN radio_traffic r ON 'group:' || r.id = g.ref "
                              f"WHERE r.{col} = ? AND g.at < ? AND g.at >= ?", (t[col], t["start"], t["start"] - CONFIRM_S)):
            if self._elsewhere(g["incident_id"], [text]):
                continue                                 # to another command: its units
            for s in self.store.q("SELECT * FROM auto_steps WHERE ref = ? AND undone_at IS NULL ORDER BY id", (g["ref"],)):
                if s["kind"] == "status":
                    self._put_back(s, TAKEN)
                elif s["kind"] == "release?":
                    with self.store.tx() as db:
                        db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?",
                                   (self.clock(), TAKEN, s["id"]))

    def _kept_after(self, t: dict) -> None:
        """60 Control's continue order or hold for a unit that words just before (or just after, read late) took off,
        named cleanly: back on."""
        if not t["dispatcher"]:
            return
        col = "talkgroup" if t["talkgroup"] is not None else "channel"
        for g in self.store.q(f"SELECT g.incident_id, g.ref, g.keep FROM auto_group g JOIN radio_traffic r ON 'group:' || "
                              f"r.id = g.ref WHERE r.{col} = ? AND r.id != ? AND g.at >= ? AND g.at <= ?",
                              (t[col], t["id"], t["start"] - CONFIRM_S, t["start"] + CONFIRM_S)):
            codes: set[str] = set()
            for sentence in _SENTENCE.split(" ".join(self._text(t).split())):
                if _GOING.search(sentence) or self._foreign(sentence) or self._elsewhere(g["incident_id"], [sentence]):
                    continue
                named = self.cad.hints.phrases.named(sentence)
                masked = _masked(sentence, named)
                for m in _KEEP_ON.finditer(masked):
                    first = masked[:m.start()].count("@")
                    codes |= {c for _, _, c in named[first:first + m[0].count("@")]}
            if not codes:
                continue
            with self.store.tx() as db:                  # an open question leaves them out too
                db.execute("UPDATE auto_group SET keep = ? WHERE incident_id = ? AND ref = ?",
                           (json.dumps(sorted(codes | set(json.loads(g["keep"])))), g["incident_id"], g["ref"]))
            for x in self.store.q("SELECT * FROM auto_steps WHERE ref = ? AND incident_id = ? AND kind = 'status' AND "
                                  "undone_at IS NULL", (g["ref"], g["incident_id"])):
                if x["unit"] in codes:
                    self._put_back(x, TAKEN)

    def _put_back(self, s: dict, operator: str = "Radio · auto") -> bool:
        """One released unit back on its call, as a person's undo would, but left to the automation."""
        iid = s["incident_id"]
        if self.store.incident(iid)["status"] not in ("pending", "active"):
            return False
        try:
            self.auto.undo(iid, s["id"], operator, mark=False)
        except CadError:
            return False                                 # on another call, or out of service, since
        self.auto._after_back(iid)
        return True

    # -- which call, which units ---------------------------------------------------------------------------------------

    def _units(self, iid: int) -> list[tuple[dict, dict]]:
        """Our rigs on the call now, assumed ones too: never a placeholder or one out of service."""
        L, out = self.store.lists, []
        for a in self.store.q("SELECT * FROM assignments WHERE incident_id = ? AND cleared_at IS NULL ORDER BY id", (iid,)):
            u = self.store.unit(a["unit_id"])
            if u["response"] == "fire" and u["board"] and not L.placeholder(u["name"]) and L.role(u["status"]) != "oos":
                out.append((u, a))
        return out

    def _linked(self, tid: str, whys: tuple = _WHYS) -> set[int]:
        """The calls the radio log has the transmission on for who spoke, or its turn (whys: else). A turn's link
        only where the linked unit's turn is right next to it."""
        return {r["incident_id"] for r in self.store.q(
            f"SELECT incident_id FROM radio_links l WHERE traffic_id = ? AND why IN ({','.join('?' * len(whys))}) AND "
            "(why != 'dispatcher' OR EXISTS (SELECT 1 FROM radio_traffic a JOIN radio_traffic b ON b.call_id = a.call_id "
            "AND b.id != a.id AND ABS(b.turn - a.turn) <= 1 AND b.dispatcher = 0 JOIN radio_links k ON k.traffic_id = "
            "b.id AND k.incident_id = l.incident_id AND k.why IN ('unit', 'dispatcher') WHERE a.id = l.traffic_id))",
            (tid, *whys))}

    def _foreign(self, text: str) -> bool:
        """Another town named (its department's units, then)."""
        L = self.store.lists
        towns = {*(a for a, town in L.geo_town_aliases.items() if town.lower() not in _TOWNS),
                 *(town.lower() for town in L.geo_town_order)} - set(_TOWNS)
        text = re.sub("|".join(_TOWNS), " ", _spelled(text).lower())
        return any(re.search(rf"(?<![\w']){re.escape(a)}(?![\w'])", text) for a in towns)

    def _elsewhere(self, iid: int, texts: list[str]) -> bool:
        """A command or a department named that isn't this call's."""
        inc = self.store.incident(iid)
        ours = [inc.get(k) for k in ("address", "address_raw", "place", "place_address", "cross_street")]
        ours += [r["department"] for r in self.store.q("SELECT o.department FROM outside_assignments a JOIN outside_units o "
                                                       "ON o.id = a.outside_id WHERE a.incident_id = ? AND a.removed_at "
                                                       "IS NULL", (iid,))]
        known = set(re.findall(r"[a-z]+", " ".join(str(x or "") for x in [*ours, *_TOWNS]).lower()))
        for text in map(_spelled, texts):
            for two in _COMMAND.findall(_masked(text, self.cad.hints.phrases.named(text))):
                words = two.lower().split()
                if words[-1] not in _NO_NAME and not words[-1].isdigit() and not known & (set(words) - _NO_NAME):
                    return True
        return False

    def _calls(self, t: dict, earlier: list[dict], units: list[dict]) -> tuple[list[int], bool]:
        """(the calls the words may be about, sure it is that one). units: the unit lines 60 Control's answers."""
        opchan, cfg = self.cad.opchan, self.cad.hints.cfg
        at, tg = t["start"], t["talkgroup"]
        live = [r["id"] for r in self.store.q("SELECT id FROM incidents WHERE status IN ('pending', 'active') AND "
                                              "created_at <= ? ORDER BY id", (at,))]
        here = [i for i in opchan.on_at(opchan.windows(at, at, int(tg)), int(tg), at) if i in live] if tg is not None else []
        if not here and not (t["channel"] in cfg.channels or (tg is not None and tg in cfg.talkgroups)):
            return [], False
        on = {i: {u["name"] for u, _ in self._units(i)} for i in live}

        def speaks(r: dict, i: int) -> bool:
            """Its speaker is on that call, or the radio log has the transmission there."""
            return (self._speaker(r) in on[i] or bool({_key(x) for x in self._rigs(r)} & set(opchan._outside(i, r["start"])))
                    or i in self._linked(r["id"]))

        base = here or live
        named, linked = self._named(t), self._linked(t["id"])
        calls = [i for i in base if any(speaks(r, i) for r in units)]
        tied = bool(calls)
        if not calls and not any(self._speaker(r) or len(self._rigs(r)) == 1 for r in units):
            calls = [i for i in base if on[i] & named or i in linked or here == [i]]    # 60 Control's own line
            tied = bool(calls)
        if not calls:        # nothing ties them: asked, where the log has a mention or ours spoke there just now
            spoke = {self._speaker(r) for r in earlier if not r["dispatcher"]}
            mentioned = {i for r in [t, *units] for i in self._linked(r["id"], ("mention",))}
            calls = [i for i in base if on[i] & spoke or i in mentioned]
        if len(calls) > 1:
            calls = [i for i in calls if on[i] & named] or calls
        if len(calls) != 1 or not tied:
            return calls, False
        if here:
            return calls, True
        moved = any(c["tg"] not in cfg.talkgroups for c in opchan.of(calls)[calls[0]])
        # another call just opened, no unit of ours on it yet: may be what is meant
        empty = self.store.q("SELECT id FROM incidents i WHERE status IN ('queued', 'pending', 'active') AND id != ? AND "
                             "created_at >= ? AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.incident_id = i.id)",
                             (calls[0], self.clock() - ASSIGN_WINDOW_S))
        return calls, not moved and all(self.auto._notif_held(r["id"]) for r in empty)

    def _said_since(self, t: dict) -> set[str]:
        """The units that said they are responding or on location after it."""
        out = {r["unit"] for r in self.store.q("SELECT unit FROM status_hints WHERE intent IN ('enroute', 'onscene') AND "
                                               "heard_at > ? AND outcome NOT IN ('dismissed', 'unplaced')", (t["start"],))}
        hints = self.cad.hints
        for r in self.store.q("SELECT * FROM radio_traffic WHERE start > ? AND start <= ? AND voice = 0 AND text != ''",
                              (t["start"], t["start"] + SINCE_S)):
            if not sourcekeys.is_context(r):
                out |= {u for u, (f, _) in hints._read(r, hints.fine_ok, hints.going_ok).items()
                        if f.intent in ("enroute", "onscene")}
        return out

    def unclear(self, iid: int, keep: set[str]) -> tuple[set[str], set[str]]:
        """Who stays is not clearly said (a kind with a number no unit on the call has, or only counted): the kinds
        that are then all left on, and the units digits run together name."""
        units = [(u["name"], u["kind"], re.sub(r"\D", "", u["name"])) for u, _ in self._units(iid)]
        numbers = {n for _, _, n in units if n}
        kinds: set[str] = set()
        codes: set[str] = set()
        for token in keep:
            what, _, rest = token.partition(":")
            family, _, number = rest.partition(":")
            if what == "said" and not any(n == number and k in _KINDS[family] for _, k, n in units):
                kinds |= set(_KINDS[family])
                codes |= {c for c, _, n in units if n in _split(number, numbers)}
            elif token.startswith("#"):
                codes |= {c for c, _, n in units if n in _split(token[1:], numbers)}
        return kinds, codes

    def releasable(self, iid: int, t: dict, keep: set[str]) -> list[tuple[dict, dict]]:
        L, rel = self.store.lists, self.auto.rel
        staging, since = self.auto._code("staging"), self._said_since(t)
        back = {r["unit"] for r in self.store.q("SELECT s.unit FROM auto_steps s JOIN auto_group g ON g.ref = s.ref "
                                                "WHERE s.incident_id = ? AND s.kind = 'status' AND s.undone_at IS NOT NULL "
                                                "AND s.undone_by != ?", (iid, TAKEN))}     # put back since: stays
        towns = {k.removeprefix("only:") for k in keep if k.startswith("only:")}
        kinds, run_together = self.unclear(iid, keep)
        out = []
        for u, a in self._units(iid):
            if u["kind"] in kinds or u["name"] in run_together:
                continue
            marked = self.auto._marked_at(iid, f"unit:{u['name']}")
            if marked is not None and marked >= t["start"] - PERSON_S:
                continue                                     # a person's change just before: their word
            if f"#{re.sub(r'[^0-9]', '', u['name'])}" in keep or f"kind:{u['kind']}" in keep:
                continue
            town = (L.department_of(u["name"]) or "").lower()
            if towns and not any(x and x in town for x in towns):
                continue                                     # "the balance of <town>": theirs only
            doubt = self._scene_unsure(a)                    # (On scene by the sound alone: asked, below)
            if u["name"] in keep | since | back or u["status"] == staging or not rel.newer(iid, u, a, t["start"]) \
                    or (a["onscene_at"] is not None and (not doubt or a["onscene_at"] > t["start"])) \
                    or L.role(u["status"]) not in ("dispatched", "enroute", *(("onscene",) if doubt else ())):
                continue
            if (a["enroute_at"] or 0.0) > t["start"]:
                continue                                     # signed on after it was said
            out.append((u, a))
        return out

    def _ordered(self, iid: int, lines: list[dict]) -> tuple[set[str], bool]:
        """Who the lines' orders to come on keep on the call, and whether one is for nobody we can tell. lines: those
        from 60 Control, a radio nobody knows, or a unit on this call."""
        on = self._units(iid)
        here = {u["name"] for u, _ in on}
        theirs = set(self.cad.opchan._outside(iid, self.clock()))
        keep: set[str] = set()
        doubt = False
        for r in lines:
            rigs, who = self._rigs(r), self._speaker(r)
            if not r["dispatcher"] and rigs and who not in here and not {_key(x) for x in rigs} & theirs:
                continue
            text = self._text(r)
            if _ORDER.search(text) and self._elsewhere(iid, [text]):
                continue
            codes, numbers, kinds, unknown = orders(text, self.cad.hints.phrases)
            mine = {re.sub(r"\D", "", c): c for c in here}
            keep |= codes | {mine[n] for n in numbers if n in mine} | {f"kind:{k}" for k in kinds}
            doubt = doubt or unknown or bool(kinds) or bool(numbers - set(mine))
        return keep, doubt

    def _apply(self, t: dict, said: str, keep: set[str], earlier: list[dict], units: list[dict], doubt: bool,
               lines: list[dict]) -> None:
        calls, sure = self._calls(t, earlier, units)
        ref = f"{REF}{t['id']}"
        for iid in calls:
            if not self.auto.tracked(iid) or self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND "
                                                            "ref = ?", (iid, ref)) or self._elsewhere(iid, [self._text(r) for r in [t, *units]]):
                continue
            more, unsure = self._ordered(iid, [t, *lines])
            stay = keep | more
            go = self.releasable(iid, t, stay)
            if not go:
                continue
            if sure and not doubt and not unsure and not self.unclear(iid, stay)[0]:
                self._mark(iid, ref, stay, t["start"])
                asked = [x for x in go if self._scene_unsure(x[1])]
                self._release(iid, t, said, [x for x in go if x not in asked], ref)
                if asked:
                    self._ask_release(iid, t, said, asked, ref)
            elif not self.store.one("SELECT 1 AS x FROM auto_steps s JOIN auto_group g ON g.ref = s.ref WHERE "
                                    "s.incident_id = ? AND s.kind = 'release?' AND g.at > ? AND "
                                    "COALESCE(s.undone_by, '') != ?", (iid, t["start"] - ASK_AGAIN_S, TAKEN)):
                self._mark(iid, ref, stay, t["start"])
                self._ask_release(iid, t, said, go, ref)

    def _scene_unsure(self, a: dict) -> bool:
        return a["onscene_at"] is not None and self.store.one(
            "SELECT 1 AS x FROM auto_onscene WHERE assignment_id = ? AND marked = 1", (a["id"],)) is not None

    def _ask_release(self, iid: int, t: dict, said: str, go: list, ref: str) -> None:
        self._close_questions(iid, "60 Control · auto")          # one open question: the newest words'
        names = ", ".join(u["name"] for u, _ in go)
        self.auto._step(iid, "release?", "radio", f"All other units back: release {names}? (radio: “{said}”)",
                        t["start"], ref=ref, own_event=True, operator="60 Control · auto")

    def _close_questions(self, iid: int, operator: str) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE incident_id = ? AND kind = 'release?' "
                       "AND undone_at IS NULL AND ref LIKE ?", (self.clock(), operator, iid, f"{REF}%"))

    def _mark(self, iid: int, ref: str, keep: set[str], at: float) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO auto_group (incident_id, ref, keep, at) VALUES (?, ?, ?, ?)",
                       (iid, ref, json.dumps(sorted(keep)), at))

    def _release(self, iid: int, t: dict, said: str, go: list, ref: str) -> None:
        L, rel, op, at = self.store.lists, self.auto.rel, "60 Control · auto", t["start"]
        why = f"All other units back (60 Control {_hm(at)}: “{said}”)"
        names = []
        for u, a in go:
            if not self.store.is_assumed(iid, u["id"]):
                if rel._free(iid, u, a, at, "radio", op, why, f"“{said}”", ref):
                    names.append(u["name"])
            elif self.store.full_off(iid, u["id"], op, why, ""):
                now = self.store.unit(u["id"])["status"]
                self.auto._step(iid, "status", "radio", f"{u['name']} {L.status_phrase(now, u['name'], u['board'])}: "
                                f"“{said}”", at, unit=u, prev=u["status"], status=now, ref=ref, event_kind="status")
                names.append(u["name"])
        if names:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{why}: {', '.join(names)} released", op, at=self.clock())
            rel._after(iid)

    # -- back on --------------------------------------------------------------------------------------------------------

    def _back_on(self, t: dict) -> None:
        """A unit these words took off says it is responding or on location since, or turns out to have said them."""
        hints = self.cad.hints
        heard = {u: f.intent for u, (f, _) in hints._read(t, hints.fine_ok, hints.going_ok).items()
                 if f.intent in ("enroute", "onscene") and not _HOME.search(self._text(t))}
        speaker = self._speaker(t) if self._read(t)[0] else ""
        for code in {*heard, speaker} - {""}:
            s = self.store.one("SELECT s.*, g.at AS said_at FROM auto_steps s JOIN auto_group g ON g.ref = s.ref AND "
                               "g.incident_id = s.incident_id WHERE s.unit = ? AND s.kind = 'status' AND s.undone_at IS "
                               "NULL ORDER BY s.id DESC LIMIT 1", (code,))
            if s is None or (on := self._kept_card(s["incident_id"])) is None:
                continue
            after = code in heard and s["said_at"] < t["start"] <= s["said_at"] + BACK_S
            if not after and not (code == speaker and s["said_at"] - CONFIRM_S <= t["start"] <= s["said_at"]):
                continue
            if after and any(c != on for c in self.auto._just_opened()):
                continue                                 # may be going to that one: a person's
            if (self._put_back(s) if on == s["incident_id"] else after and self._move_back(s, on)) and after:
                status = hints.status_for(heard[code])
                if self.auto._rank(status) > self.auto._rank(self.store.unit(s["unit_id"])["status"]):
                    try:
                        self.store.set_unit_status(s["unit_id"], status, "Radio · auto", by="radio",
                                                   why=f"Status from radio (heard {_hm(t['start'])})")
                    except CadError:
                        continue

    def _kept_card(self, iid: int) -> int | None:
        """The open call this one is, or was folded into."""
        for _ in range(9):
            if self.store.incident(iid)["status"] in ("pending", "active"):
                return iid
            m = self.store.one("SELECT into_id FROM incident_merges WHERE incident_id = ?", (iid,))
            if m is None:
                return None
            iid = m["into_id"]
        return None

    def _move_back(self, s: dict, iid: int) -> bool:
        """A unit released from a card since folded: onto the card that was kept, while it is still free."""
        u = self.store.unit(s["unit_id"])
        if u["incident_id"] is not None or self.store.lists.role(u["status"]) != "free":
            return False
        self.store.assign(iid, [u["id"]], "Radio · auto", verb="dispatched")
        with self.store.tx() as db:
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ?, incident_id = ? WHERE id = ?",
                       (self.clock(), "Radio · auto", iid, s["id"]))
            db.execute("INSERT OR IGNORE INTO auto_group (incident_id, ref, keep, at) SELECT ?, ref, keep, at FROM "
                       "auto_group WHERE incident_id = ? AND ref = ?", (iid, s["incident_id"], s["ref"]))
        self.auto._after_back(iid)
        return True

    # -- asked ----------------------------------------------------------------------------------------------------------

    def _asked(self, iid: int, sid: int) -> tuple[dict, set[str]] | None:
        """A question's transmission and the units it never takes off."""
        s = self.store.one("SELECT s.ref, g.keep, g.at FROM auto_steps s JOIN auto_group g ON g.ref = s.ref "
                           "WHERE s.id = ? AND s.incident_id = ?", (sid, iid))
        if s is None:
            return None
        t = self.store.one("SELECT * FROM radio_traffic WHERE id = ?", (s["ref"].removeprefix(REF),))
        return t or {"id": "", "start": s["at"]}, set(json.loads(s["keep"]))     # (gone from the log since)

    def pending(self, inc: dict, step: dict) -> dict | None:
        """The question still to answer, with the units it would release now. None: nothing to release."""
        got = self._asked(inc["id"], step["id"])
        if got is None:
            return None
        self.cad.hints._refresh()
        names = [u["name"] for u, _ in self.releasable(inc["id"], *got)]
        return dict(step, units=names, text=f"All other units back: release {', '.join(names)}?") if names else None

    def answer(self, iid: int, s: dict, release: bool, operator: str = "") -> dict:
        """Under AutoDispatch's lock. Released: the same words' question on another call is answered with it."""
        L, names = self.store.lists, []
        if release:
            if self.store.incident(iid)["status"] not in ("pending", "active"):
                raise CadError("the call is closed")
            got = self._asked(iid, s["id"])
            self.cad.hints._refresh()
            units = self.releasable(iid, *got) if got else []
            if not units:
                raise CadError("those units are off the call already")
            names = [u["name"] for u, _ in units]
            self.auto.mark_units(iid, names, operator)
            for u, _ in units:
                self.store.set_unit_status(u["id"], L.free_for(u["name"], u["board"]), operator,
                                           why="All other units back", by=PERSON, release=True)
        self._close_questions(iid, operator)
        with self.store.tx() as db:
            if release:                                  # the same words' question on another call
                db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE kind = 'release?' AND ref = ? AND "
                           "undone_at IS NULL", (self.clock(), operator, s["ref"]))
            else:
                self.store._event(db, iid, "auto", "All other units back: release dismissed", operator, at=self.clock())
        return {"ok": True, "step": s["id"], "incident_id": iid, "released": names}


def _hm(t: float) -> str:
    from sizeup.cad.automode import _hm
    return _hm(t)
