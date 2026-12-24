"""Tokens, light stemming and typo correction."""

from __future__ import annotations

import re
from collections.abc import Mapping

import regex

STOP = frozenset(
    """a an the and or of for to in on at with my me i you your is are be it that this from some something
gift gear need want looking good nice best great please can which what who as by""".split()
)
MAX_WORD = 50  # Longer runs of letters are not words, and would not fit in the word index.
WORD = regex.compile(r"[^\W_]+(?:'[^\W_]+)?")


def query_key(query: str) -> str:
    """Searches that differ only in capitals and spaces are the same search."""
    return " ".join(query.lower().split())


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and re.search(r"(?:ss|x|ch|sh)es$", word):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            root = word[: -len(suffix)]
            if len(root) > 3 and root[-1] == root[-2] and root[-1] not in "ls":
                root = root[:-1]
            return root
    return word


def words(text: str) -> list[str]:
    return [w for w in WORD.findall(text.lower().replace("’", "'")) if len(w) <= MAX_WORD]


def tokens(text: str) -> list[str]:
    return [stem(w) for w in words(text) if w not in STOP]


def distance(a: str, b: str, limit: int) -> int:
    """Edit distance where a swap of neighbours counts once. Returns limit + 1 when further apart."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before: list[int] = []
    last = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            cost = min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, before[j - 2] + 1)
            row.append(cost)
        if min(row) > limit:
            return limit + 1
        before, last = last, row
    return last[-1]


def allowed_typos(word: str) -> int:
    """Short words are left alone: too many are one letter apart."""
    if len(word) < 5 or word.isdigit():
        return 0
    return 1 if len(word) < 8 else 2


def correct(word: str, vocabulary: Mapping[str, int]) -> str | None:
    """Closest known word, or None. `vocabulary` maps stems to the number of products that have them."""
    limit = allowed_typos(word)
    if not limit:
        return None
    letters, best = set(word), None
    for known, count in vocabulary.items():
        # One edit changes at most two letters of the set, which rules most words out quickly.
        if len(known) < 4 or known.isdigit() or len(letters ^ set(known)) > 2 * limit:
            continue
        d = distance(word, known, limit)
        if d <= limit:
            rank = (d, known[0] != word[0], -count, known)
            if best is None or rank < best:
                best = rank
    return best[3] if best else None
