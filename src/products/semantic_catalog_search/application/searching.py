"""Answering a search inside the request: words, filters and typing mistakes at once, and meaning as soon
as a job has embedded the search text. API processes never load the embedding model."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import UUID

from foundation.application.ports import Embedder
from foundation.domain.errors import Conflict
from products.semantic_catalog_search.domain.catalog import Product
from products.semantic_catalog_search.domain.query import (
    FilterName,
    Filters,
    ParsedQuery,
    Vocabulary,
    color_words,
    misspelled,
    parse,
    query_stems,
)
from products.semantic_catalog_search.domain.ranking import (
    NEAREST,
    Concepts,
    Corpus,
    Reasons,
    by_keywords,
    explain,
    rank,
    relaxations,
)
from products.semantic_catalog_search.domain.reading import Reading
from products.semantic_catalog_search.domain.text import allowed_typos, query_key, tokens

from .ports import CatalogState, CatalogStore, CatalogUnits, WorkStatus

QUERY_JOB = "catalog.query"
CLAUDE = "Claude's reading"


class Meaning(StrEnum):
    USED = "used"
    PENDING = "pending"  # a job is embedding this search; ask again in a moment
    NOT_READY = "not_ready"  # the catalog has no embeddings yet
    NOT_NEEDED = "not_needed"  # the search has only filters


@dataclass(frozen=True)
class SearchOptions:
    limit: int = 20
    ignore: Collection[FilterName] = ()
    exact: bool = False
    use_reading: bool = False
    record: bool = True


@dataclass(frozen=True)
class Result:
    product: Product
    score: float
    reasons: Reasons


@dataclass(frozen=True)
class Found:
    parsed: ParsedQuery
    filters: Filters
    relaxed: Sequence[FilterName]
    expansions: dict[str, list[str]]
    total: int
    results: Sequence[Result]


@dataclass(frozen=True)
class Answer:
    found: Found
    meaning: Meaning
    dropped: Sequence[str] = ()
    labels: dict[str, int] = field(default_factory=dict)


class Searching:
    def __init__(self, units: CatalogUnits, embedder: Embedder, concepts: Concepts):
        self._units, self._embedder, self.engine = units, embedder, SearchEngine(concepts)

    async def search(self, org_id: UUID, query: str, options: SearchOptions) -> Answer:
        async with self._units(org_id) as unit:
            store = unit.store
            state = await store.state()
            if state is None or not state.products:
                raise Conflict("Add a catalog first.")
            reading = await _reading(store, query, state) if options.use_reading else Reading()
            parsed = await self.engine.understand(store, query, options.exact)
            vector, meaning = await _query_vector(store, state, parsed.text)
            if meaning is Meaning.PENDING and await store.want_query_vector(parsed.text):
                await unit.jobs.add(QUERY_JOB, {"text": parsed.text}, org_id)
            found = await self.engine.run(store, state, parsed, reading, vector, options.limit, options.ignore)
            labels = await store.labels(query_key(query))
            plain = not options.ignore and not options.exact and not options.use_reading
            if options.record and plain:
                await store.log_search(query_key(query), found.total)
        return Answer(found, meaning, reading.dropped, labels)

    async def embed_query(self, org_id: UUID, text: str) -> None:
        vectors = await self._embedder.embed([text])
        async with self._units(org_id) as unit:
            await unit.store.save_query_vectors({text: vectors[0]})

    async def give_up_query(self, org_id: UUID, text: str) -> None:
        """The next search for this text starts a new job."""
        async with self._units(org_id) as unit:
            await unit.store.forget_unfinished_vector(text)


async def _query_vector(store: CatalogStore, state: CatalogState, text: str) -> tuple[Any | None, Meaning]:
    if not text:
        return None, Meaning.NOT_NEEDED
    if not state.embedded:
        return None, Meaning.NOT_READY
    vector = await store.query_vector(text)
    return vector, Meaning.PENDING if vector is None else Meaning.USED


async def _reading(store: CatalogStore, query: str, state: CatalogState) -> Reading:
    stored = await store.reading(query=query_key(query))
    if stored is None or stored.status is not WorkStatus.READY or stored.version != state.version:
        raise Conflict("Claude has not read this search yet. Ask for a reading first.")
    return stored.reading


class SearchEngine:
    """The search itself, shared by requests and the quality report."""

    def __init__(self, concepts: Concepts):
        self._concepts = concepts

    async def understand(self, store: CatalogStore, query: str, exact: bool = False) -> ParsedQuery:
        known = await store.words(query_stems(query))
        colors, brands = await store.colors(color_words(query)), await store.brands(inside=query)

        def vocabulary() -> Vocabulary:
            counts = {root: count for root, (_, count) in known.items()}
            surface = {root: written for root, (written, _) in known.items()}
            return Vocabulary(counts, surface, colors, brands, self._concepts.words)

        if not exact and (typos := misspelled(query, vocabulary())):
            shortest = min(len(t) - allowed_typos(t) for t in typos)
            longest = max(len(t) + allowed_typos(t) for t in typos)
            known |= await store.words_of_length(shortest, longest)
            # Comparing with every word of a large catalog takes long enough to hold up other requests.
            return await asyncio.to_thread(parse, query, vocabulary(), exact)
        return parse(query, vocabulary(), exact)

    async def run(
        self, store: CatalogStore, state: CatalogState, parsed: ParsedQuery, reading: Reading | None = None,
        vector: Any | None = None, limit: int = 20, ignore: Collection[FilterName] = (),
    ) -> Found:
        reading = reading or Reading()
        expansions = self._concepts.expand(parsed.terms)
        if reading.terms:
            expansions[CLAUDE] = [t for t in reading.terms if t not in parsed.terms]
        filters = parsed.filters.completed_by(reading.filters).without(ignore)
        extra = sorted({t for terms in expansions.values() for t in terms})
        if not parsed.terms and not extra:
            return await self._browse(store, parsed, filters, limit)
        near = await store.nearest(vector, NEAREST) if vector is not None else {}
        stems = {*parsed.terms, *extra}
        matches = await store.matches(stems, near, filters)
        ranking = rank(matches, parsed.terms, extra, near, await _corpus(store, state, stems), filters)
        top = ranking.hits[:limit]
        products = await store.products([hit.id for hit in top])
        results = [
            Result(product, hit.score, explain(product, parsed.terms, expansions, near.get(hit.id)))
            for hit in top if (product := products.get(hit.id))
        ]
        return Found(parsed, ranking.filters, ranking.relaxed, expansions, len(ranking.hits), results)

    async def baseline(self, store: CatalogStore, state: CatalogState, query: str, limit: int) -> list[str]:
        """Product ids found by plain keywords."""
        stems = set(tokens(query))
        matches = await store.matches(stems, [], Filters())
        ids = by_keywords(matches, stems, await _corpus(store, state, stems))[:limit]
        products = await store.products(ids)
        return [products[i].sku for i in ids if i in products]

    async def _browse(self, store: CatalogStore, parsed: ParsedQuery, filters: Filters, limit: int) -> Found:
        """The search has only filters, so the best rated products come first."""
        if not filters:
            return Found(parsed, filters, [], {}, 0, [])
        for step in relaxations(filters):
            total, rated = await store.browse(step.filters, limit)
            if total:
                break
        products = await store.products([key for key, _ in rated])
        results = [
            Result(product, round(rating / 5, 4), Reasons([], [], None))
            for key, rating in rated if (product := products.get(key))
        ]
        return Found(parsed, step.filters, step.relaxed, {}, total, results)


async def _corpus(store: CatalogStore, state: CatalogState, stems: Collection[str]) -> Corpus:
    counts = {root: count for root, (_, count) in (await store.words(stems)).items()}
    return Corpus(state.products, state.average_length, counts)
