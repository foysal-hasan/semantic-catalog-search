"""Hybrid ranking: keywords (BM25), thesaurus concepts and closeness in meaning."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from .catalog import FIELD_WEIGHTS, Product
from .query import FilterName, Filters
from .text import stem, tokens, words

WEIGHTS = {"keyword": 1.0, "concept": 0.7, "meaning": 1.0}
MEANING_FLOOR = 0.55  # Unrelated texts still score about this much with the embedding model.
MEANING_MIN = 0.62  # A product found by meaning alone must be at least this close.
MEANING_SPAN = 0.15  # A weak best match must not be stretched to a full score.
CUTOFF = 0.25  # Drop the long tail below this share of the top score.
NEAREST = 50
K1, B = 1.2, 0.75


@dataclass(frozen=True)
class Corpus:
    products: int
    average_length: float
    frequency: Mapping[str, int]  # stem -> products that have it


@dataclass(frozen=True)
class Match:
    """A product that has a searched word or is close in meaning."""

    id: UUID
    position: int
    rating: float
    length: float
    weights: Mapping[str, float]  # searched stem -> weight in this product
    fits: bool  # passes price, rating, stock and exclusions
    color_fits: bool
    brand_fits: bool


@dataclass(frozen=True)
class Scored:
    id: UUID
    score: float


@dataclass(frozen=True)
class Ranking:
    hits: Sequence[Scored]
    filters: Filters  # the ones that were applied in the end
    relaxed: Sequence[FilterName]


class Concepts:
    """An editable thesaurus. When every word of a trigger is in the query, its terms are searched too."""

    def __init__(self, raw: Iterable[Mapping[str, Any]]):
        self._concepts = [
            (c["name"], [frozenset(tokens(t)) for t in c["triggers"]], sorted({stem(w) for w in c["terms"]}))
            for c in raw
        ]
        self.words = frozenset(word for _, triggers, _ in self._concepts for t in triggers for word in t)

    def expand(self, terms: Iterable[str]) -> dict[str, list[str]]:
        present = set(terms)
        return {
            name: [t for t in extra if t not in present]
            for name, triggers, extra in self._concepts
            if any(trigger and trigger <= present for trigger in triggers)
        }


def bm25(matches: Iterable[Match], terms: Iterable[str], corpus: Corpus) -> dict[UUID, float]:
    scores: defaultdict[UUID, float] = defaultdict(float)
    wanted = set(terms)
    rarity = {t: _rarity(corpus.products, corpus.frequency.get(t, 0)) for t in wanted}
    for m in matches:
        norm = K1 * (1 - B + B * m.length / corpus.average_length)
        for term in wanted & m.weights.keys():
            weight = m.weights[term]
            scores[m.id] += rarity[term] * weight * (K1 + 1) / (weight + norm)
    return dict(scores)


def _rarity(products: int, having: int) -> float:
    return math.log(1 + (products - having + 0.5) / (having + 0.5))


def by_keywords(matches: Sequence[Match], terms: Iterable[str], corpus: Corpus) -> list[UUID]:
    """Plain BM25 with no query understanding. This is the baseline in the quality report."""
    scores = bm25(matches, terms, corpus)
    position = {m.id: m.position for m in matches}
    return sorted(scores, key=lambda key: (-scores[key], position[key]))


@dataclass(frozen=True)
class Relaxation:
    filters: Filters
    relaxed: Sequence[FilterName]


def relaxations(filters: Filters) -> Iterator[Relaxation]:
    """Never show an empty page over a colour or brand, but say so. Price limits always stay."""
    relaxed: tuple[FilterName, ...] = ()
    yield Relaxation(filters, relaxed)
    for name in (FilterName.COLOR, FilterName.BRAND):
        if getattr(filters, name.value):
            relaxed = (*relaxed, name)
            filters = filters.without([name])
            yield Relaxation(filters, relaxed)


def rank(
    matches: Sequence[Match], terms: Sequence[str], extra: Sequence[str], meaning: Mapping[UUID, float],
    corpus: Corpus, filters: Filters,
) -> Ranking:
    """`meaning` maps products to cosine similarity."""
    parts = {
        "keyword": bm25(matches, terms, corpus),
        "concept": bm25(matches, extra, corpus),
        "meaning": {key: s - MEANING_FLOOR for key, s in meaning.items() if s > MEANING_FLOOR},
    }
    tops = {name: max(values.values(), default=0.0) for name, values in parts.items()}
    tops["meaning"] = max(tops["meaning"], MEANING_SPAN)
    scores = {
        m.id: sum(WEIGHTS[name] * values.get(m.id, 0) / tops[name] for name, values in parts.items() if tops[name])
        for m in matches
        if m.id in parts["keyword"] or m.id in parts["concept"] or meaning.get(m.id, 0) >= MEANING_MIN
    }
    for step in relaxations(filters):
        active = step.filters
        hits = [
            m for m in matches
            if m.id in scores and m.fits and (m.color_fits or not active.color) and (m.brand_fits or not active.brand)
        ]
        if hits:
            break
    floor = CUTOFF * max((scores[m.id] for m in hits), default=0)
    hits = [m for m in hits if scores[m.id] >= floor]
    hits.sort(key=lambda m: (-round(scores[m.id], 6), -m.rating, m.position))
    return Ranking([Scored(m.id, round(scores[m.id], 4)) for m in hits], step.filters, step.relaxed)


@dataclass(frozen=True)
class Reasons:
    matched: list[str]  # searched words as they are written in the product
    concepts: list[str]
    similarity: float | None


def explain(
    product: Product, terms: Iterable[str], expansions: Mapping[str, Sequence[str]], similarity: float | None
) -> Reasons:
    written: dict[str, str] = {}
    for name in FIELD_WEIGHTS:
        for word in words(product.field(name)):
            written.setdefault(stem(word), word)
    return Reasons(
        [written[t] for t in dict.fromkeys(terms) if t in written],
        [name for name, extra in expansions.items() if any(t in written for t in extra)],
        round(similarity, 2) if similarity is not None and similarity >= MEANING_MIN else None,
    )
