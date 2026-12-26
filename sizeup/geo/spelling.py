"""A misspelt word of a typed search, put right against the words that can be found (#1257). Pure string functions.

Only for a word that begins none of the known words (else it may simply not be finished), of MIN_LEN letters or more; a
letter added, dropped, changed or swapped with its neighbour is one slip, and a word allows one, two from LONG letters.
The end of the known word is not counted: the word may still be being typed."""
from __future__ import annotations

from bisect import bisect_left

MIN_LEN = 4
LONG = 8
PER_WORD = 3             # the closest readings tried for each misspelt word


def distances(typed: str, word: str) -> tuple[int, int]:
    """(slips between typed and the closest beginning of word, slips between the two whole)."""
    before, prev = None, list(range(len(typed) + 1))
    best = prev[-1]
    for i, w in enumerate(word, 1):
        cur = [i] + [0] * len(typed)
        for j, t in enumerate(typed, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (w != t))
            if before is not None and j > 1 and t == word[i - 2] and typed[j - 2] == w:
                cur[j] = min(cur[j], before[j - 2] + 1)
        before, prev = prev, cur
        best = min(best, cur[-1])
    return best, prev[-1]


def closest(typed: str, vocab: list[str]) -> list[str]:
    """The known words nearest a misspelt one, the best first, at most PER_WORD."""
    most = 2 if len(typed) >= LONG else 1
    letters = set(typed)
    found = []
    for word in vocab:
        if len(word) < len(typed) - most or len(letters - set(word)) > most:
            continue
        start, whole = distances(typed, word)
        if start <= most:
            found.append((start, whole, word[0] != typed[0], word))
    return [f[-1] for f in sorted(found)[:PER_WORD]]


def readings(words: list[str], vocab: list[str]) -> list[str]:
    """What was typed with its misspelt words put right, the likeliest first; [] when no word is misspelt, or one is
    that has no near reading. vocab: the known words, sorted."""
    wrong = {}
    for n, w in enumerate(words):
        if len(w) < MIN_LEN or not w.isalpha():
            continue
        at = bisect_left(vocab, w)
        if at < len(vocab) and vocab[at].startswith(w):
            continue
        near = closest(w, vocab)
        if not near:
            return []
        wrong[n] = near
    if not wrong:
        return []
    best = [wrong[n][0] if n in wrong else w for n, w in enumerate(words)]
    out = [best]
    for n, near in wrong.items():                      # then one word at a time read the next way
        out += [best[:n] + [other] + best[n + 1:] for other in near[1:]]
    return [" ".join(r) for r in out]
