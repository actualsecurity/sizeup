"""No alarm word is ever suggested to a speech-to-text engine (#1693).

A model given words to expect can write one of them over noise or a word it didn't get. For a street that is a wrong
street; for "mayday" it is a false alarm on every phone. So the words that raise an alarm (sizeup/cad/alarms.py: the
built-in phrases, always, and the ones set in Settings), and the airband's distress words, never go into whisper's
prompt, a llama-asr model's context list or a private term list's vocabulary. A model that writes one heard it.

    clean_list   terms, names, call signs: an item that holds an alarm phrase, or is only words of one, is left out
    clean_text   a prompt's text: the same for each of its pieces (between commas and full stops), the rest as it was

What is left never holds an alarm phrase, not even across two neighbours ("... firefighter" next to "down ...").
"""

from __future__ import annotations

import re
from functools import lru_cache
from itertools import islice
from typing import Iterable

from sizeup.cad.alarms import GAP, KEYWORDS, find, phrase_items, tokens

DISTRESS = ("mayday", "may day", "pan pan", "panpan", "declaring an emergency", "declare an emergency",
            "declared an emergency")
PIECE = re.compile(r"(?<=[.,;:!?])\s+")


def _words(phrases: Iterable[str]) -> frozenset[str]:
    return frozenset(w for p in phrases for w in phrase_items(p) if w != GAP and not w.isdigit())


BUILT_IN = _words((*KEYWORDS, *DISTRESS)) - {"fire", "an"}      # (everyday words of theirs: said on every call)
# one of ours in trouble, whatever the wording ("lost a firefighter", "members trapped"): one word misheard from an alarm
OURS = frozenset("firefighter firefighters fighter fighters member members".split())
TROUBLE = frozenset("down lost missing trapped unaccounted injured hurt fell through air disoriented separated "
                    "answering collapsed".split())


@lru_cache(maxsize=16)
def _set_words(extra: tuple[str, ...]) -> frozenset[str]:
    return _words(extra)


def phrases(keywords: Iterable[str] = ()) -> tuple[str, ...]:
    """Every phrase kept out: the built-in ones, whatever Settings says, and Settings' own."""
    return tuple(dict.fromkeys((*KEYWORDS, *DISTRESS, *(str(k) for k in keywords or ()))))


def alarming(item: str, keywords: Iterable[str] = ()) -> bool:
    """This term, name or piece of a prompt could make a model write an alarm: it holds one of the phrases, or is
    nothing but words of the built-in ones ("firefighter", "member down"), or says one of ours is in trouble or an
    emergency declared in other words, or is a single word of one from Settings
    (never its longer parts: a phrase set with a rig's name in it doesn't take the rig out of the context)."""
    words = [w for w, _a, _b in tokens(item)]
    if not words:
        return False
    said = set(words)
    if said <= BUILT_IN or (said & OURS and said & TROUBLE) \
            or ("emergency" in said and any(w.startswith("declar") for w in words)):
        return True
    kws = tuple(str(k) for k in keywords or ())
    if len(words) == 1 and words[0] in _set_words(kws):
        return True
    return bool(find(item, phrases(kws))[0])


def _apart(items: list[str], sep: str, keywords: Iterable[str]) -> list[str]:
    """items without those that make an alarm phrase only together (the later one goes)."""
    want = phrases(keywords)
    while items:
        spans = find(sep.join(items), want)[1]
        if not spans:
            break
        last, at = spans[-1][1], 0
        for i, x in enumerate(items):
            at += len(x)
            if last <= at:
                del items[i]
                break
            at += len(sep)
        else:
            break
    return items


def clean_list(items: Iterable[str], keywords: Iterable[str] = (), cap: int | None = None) -> list[str]:
    """items in order, without the alarming ones: the first cap of them (the rest is not looked at: a list of thousands,
    for every clip)."""
    kws = tuple(str(k) for k in keywords or ())
    return list(islice((x for x in items if not alarming(str(x), kws)), cap))


def clean_context(items: Iterable[str], keywords: Iterable[str] = ()) -> list[str]:
    """clean_list, and no alarm phrase across neighbours: a context as it is sent (", " between its items)."""
    kws = tuple(str(k) for k in keywords or ())
    return _apart(clean_list(items, kws), ", ", kws)


def clean_text(text: str, keywords: Iterable[str] = ()) -> str:
    """A prompt without its alarming pieces; the same text when it has none."""
    text = str(text or "")
    kws = tuple(str(k) for k in keywords or ())
    pieces = PIECE.split(text)
    kept = _apart([p for p in pieces if not alarming(p, kws)], " ", kws)
    if len(kept) == len(pieces):
        return text
    out = " ".join(kept)
    return out[:-1] + "." if out.endswith((",", ";", ":")) else out


def of_app(app) -> tuple[str, ...]:
    """The phrases set in Settings on this CAD (a station's: its own, the built-in ones as a rule; the hub's lists
    reach it already clean). The built-in ones when they can't be read."""
    try:
        return tuple(app.cad.alarms.config()["keywords"])
    except Exception:  # noqa: BLE001 - never in the way of a clip: the built-in phrases are kept out all the same
        return ()
