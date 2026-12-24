"""Turns "blue rain jacket under $90 not wool" into filters and search words."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum

from .text import STOP, allowed_typos, correct, stem, words

_NUMBER = (
    r"[$€£]?\s*([0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?)(?![0-9.,]*[0-9])"
    r"(?!\s*(?:kg|g|lbs?|oz|ounces?|cm|mm|m|km|ft|foot|feet|yards?|inch(?:es)?|l|litres?|liters?|ml|gallons?|w|watts?|v"
    r"|volts?|mah|[gt]b|lumens?|stars?|people|persons?|years?|yrs?|months?|weeks?|days?|hours?|hrs?|minutes?|mins?"
    r"|pieces?|pcs|percent)\b|\s*[%°])"
    r"(?:\s*(?:[$€£]|(?:dollars?|bucks|euros?|pounds|usd|eur|gbp)\b))?"
)
BETWEEN = re.compile(rf"\b(?:between|from)\s+{_NUMBER}\s+(?:and|to)\s+{_NUMBER}", re.I)
UNDER = re.compile(rf"\b(?:under|below|less than|cheaper than|up to|at most|max(?:imum)?)\s+{_NUMBER}", re.I)
OVER = re.compile(rf"\b(?:over|above|more than|at least|min(?:imum)?)\s+{_NUMBER}", re.I)
AROUND = re.compile(rf"\b(?:around|about)\s+{_NUMBER}", re.I)
RATING = re.compile(
    r"\b(?:rated\s+)?(?:at least|above|over)?\s*([1-5](?:\.[0-9])?)\s*\+?\s*stars?\b(?:\s*(?:and up|or more|plus)\b)?"
    r"|\brated (?:above|over|at least) ([1-5](?:\.[0-9])?)",
    re.I,
)
STOCK = re.compile(r"\b(?:in stock|available now)\b", re.I)
EXCLUDE = re.compile(
    r"\b(?:not|no|without|except)\s+([a-z]{3,}(?:\s+n?or\s+[a-z]{3,})*)|(?<!\S)-([a-z]{3,})", re.I
)
NEGATIVE = {"not", "no", "without", "except"}
COLOR_SPELLINGS = {"gray": "grey", "grey": "gray"}
COLOR_ALIASES = {"tan": "beige", "cream": "beige"}  # Used when the catalog does not have the word itself.
MAX_CORRECTIONS = 8


class FilterName(StrEnum):
    PRICE_MIN = "price_min"
    PRICE_MAX = "price_max"
    RATING_MIN = "rating_min"
    IN_STOCK = "in_stock"
    COLOR = "color"
    BRAND = "brand"
    EXCLUDE = "exclude"


@dataclass(frozen=True)
class Filters:
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    rating_min: Decimal | None = None
    in_stock: bool = False
    color: tuple[str, ...] = ()  # lower case
    brand: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()  # stems

    def __bool__(self) -> bool:
        return self != Filters()

    def without(self, names: Collection[FilterName]) -> Filters:
        empty = Filters()
        return replace(self, **{n.value: getattr(empty, n.value) for n in names})

    def completed_by(self, other: Filters) -> Filters:
        """Keep these filters and add the ones that only `other` has."""
        return Filters(**{name: value or getattr(other, name) for name, value in vars(self).items()})


@dataclass(frozen=True)
class Vocabulary:
    """The catalog's words that matter for one query."""

    counts: Mapping[str, int]  # stem -> products
    surface: Mapping[str, str]  # stem -> the word as people write it
    colors: Collection[str]  # lower case
    brands: Sequence[str]
    concepts: Collection[str]  # stems the thesaurus understands

    def knows(self, word: str) -> bool:
        root = stem(word)
        return root in self.counts or root in self.concepts or bool(self.colors_named(word)) or word in COLOR_ALIASES

    def colors_named(self, word: str) -> list[str]:
        named = [c for c in dict.fromkeys((word, COLOR_SPELLINGS.get(word, word))) if c in self.colors]
        alias = COLOR_ALIASES.get(word, word)
        return named or ([alias] if alias in self.colors else [])


@dataclass(frozen=True)
class ParsedQuery:
    terms: list[str]  # stems to search
    text: str  # the same words, corrected, for the embedding
    filters: Filters
    corrections: dict[str, str] = field(default_factory=dict)


def color_words(query: str) -> list[str]:
    found = words(query)
    return sorted({*found, *(other[w] for other in (COLOR_SPELLINGS, COLOR_ALIASES) for w in found if w in other)})


def query_stems(query: str) -> list[str]:
    excluded = {stem(w) for match in EXCLUDE.finditer(query) for w in _excluded_words(match)}
    return sorted({stem(w) for w in words(query)} | excluded)


def _excluded_words(match: re.Match[str]) -> list[str]:
    """"not wool or down" excludes both."""
    return re.split(r"\s+n?or\s+", (match[1] or match[2]).lower())


def misspelled(query: str, vocabulary: Vocabulary) -> list[str]:
    """Stems of words that may be typing mistakes."""
    unknown = dict.fromkeys(stem(w) for w in words(query) if w not in STOP and not vocabulary.knows(w))
    return [root for root in unknown if allowed_typos(root)][:MAX_CORRECTIONS]


def parse(query: str, vocabulary: Vocabulary, exact: bool = False) -> ParsedQuery:
    """`exact` switches typo correction off."""
    text, filters = _take_numbers(query)
    text, exclude = _take_exclusions(text, vocabulary)
    text, brands = _take_brands(text, vocabulary.brands)
    typos = set() if exact else set(misspelled(query, vocabulary))
    terms: list[str] = []
    kept: list[str] = []
    colors: list[str] = []
    corrections: dict[str, str] = {}
    for word in words(text):
        if word in STOP or word in NEGATIVE:
            kept.append(word)
            continue
        root = stem(word)
        if root in typos and (fixed := correct(root, vocabulary.counts)):
            corrections[word] = vocabulary.surface.get(fixed, fixed)
            word, root = corrections[word], fixed
        if named := vocabulary.colors_named(word):
            colors += named
        else:
            terms.append(root)
            kept.append(word)
    filters = replace(filters, exclude=exclude, brand=brands, color=tuple(dict.fromkeys(colors)))
    return ParsedQuery(terms, " ".join(kept) if terms else "", filters, corrections)


def _cut(text: str, match: re.Match[str]) -> str:
    return text[: match.start()] + " " + text[match.end() :]


def number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _take_numbers(text: str) -> tuple[str, Filters]:
    filters = Filters()
    if m := RATING.search(text):
        filters, text = replace(filters, rating_min=Decimal(m[1] or m[2])), _cut(text, m)
    if m := BETWEEN.search(text):
        low, high = sorted((number(m[1]), number(m[2])))
        filters, text = replace(filters, price_min=low, price_max=high), _cut(text, m)
    if m := UNDER.search(text):
        filters, text = replace(filters, price_max=number(m[1])), _cut(text, m)
    if m := OVER.search(text):
        filters, text = replace(filters, price_min=number(m[1])), _cut(text, m)
    if m := AROUND.search(text):
        value = number(m[1])
        low, high = round(value * Decimal("0.8"), 2), round(value * Decimal("1.2"), 2)
        filters, text = replace(filters, price_min=low, price_max=high), _cut(text, m)
    if STOCK.search(text):
        filters, text = replace(filters, in_stock=True), STOCK.sub(" ", text)
    return text, filters


def _take_exclusions(text: str, vocabulary: Vocabulary) -> tuple[str, tuple[str, ...]]:
    """Only a word that describes products can be excluded. "without waking" stays normal text."""
    found: list[str] = []

    def take(match: re.Match[str]) -> str:
        wanted = _excluded_words(match)
        roots = [root for word in wanted if (root := stem(word)) in vocabulary.counts]
        if len(roots) < len(wanted) and stem(wanted[0]) not in roots:
            return match[0]
        found.extend(roots)
        return " "

    text = EXCLUDE.sub(take, text)
    return text, tuple(dict.fromkeys(found))


def _take_brands(text: str, brands: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    found: list[str] = []
    for name in sorted({b.lower(): b for b in brands}.values(), key=len, reverse=True):
        pattern = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I)
        if pattern.search(text):
            found.append(name)
            text = pattern.sub(" ", text)
    return text, tuple(found)
