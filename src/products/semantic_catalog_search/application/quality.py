"""Labels on results, and a report that measures search with them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from foundation.application.ports import Embedder
from foundation.domain.errors import Conflict, LimitReached, NotFound
from products.semantic_catalog_search.domain.metrics import average, measure, relevant_grades
from products.semantic_catalog_search.domain.text import query_key

from .ports import CatalogState, CatalogUnits, LoggedSearch, Report, WorkStatus
from .searching import SearchEngine

REPORT_JOB = "catalog.report"
MAX_LABELS = 5000
MAX_LABELLED_SEARCHES = 300
SEARCHES_SHOWN = 50
DEPTH = 20
EMBED_AT_ONCE = 64
NO_MEANING = "Search by meaning was not measured, because it is not ready for this catalog yet."


@dataclass(frozen=True)
class Quality:
    labelled_searches: int
    report: Report | None
    searches: Sequence[LoggedSearch]


class QualityChecks:
    def __init__(self, units: CatalogUnits, embedder: Embedder, engine: SearchEngine):
        self._units, self._embedder, self._engine = units, embedder, engine

    async def judge(self, org_id: UUID, actor: str, query: str, sku: str, grade: int | None) -> None:
        key = query_key(query)
        async with self._units(org_id) as unit:
            if not await unit.store.known_skus([sku]):
                raise NotFound("This product is not in the catalog.")
            if grade is None:
                await unit.store.remove_label(key, sku)
                return
            await unit.store.lock_labels()
            labels, searches, known = await unit.store.label_counts(key)
            if labels >= MAX_LABELS or (searches >= MAX_LABELLED_SEARCHES and not known):
                raise LimitReached(f"You can label up to {MAX_LABELLED_SEARCHES} searches. Remove some labels first.")
            await unit.store.label(key, sku, grade, actor)

    async def overview(self, org_id: UUID) -> Quality:
        async with self._units(org_id) as unit:
            _, searches, _ = await unit.store.label_counts("")
            return Quality(searches, await unit.store.report(), await unit.store.searches(SEARCHES_SHOWN))

    async def start_report(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            state = await unit.store.state()
            if state is None or not state.products:
                raise Conflict("Add a catalog first.")
            run = await unit.store.start_report()
            if run is None:
                raise Conflict("A report is already being made.")
            await unit.jobs.add(REPORT_JOB, {"run": run}, org_id)

    async def run_report(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            report, state = await unit.store.report(), await unit.store.state()
        if report is None or report.run != run or report.status is not WorkStatus.WORKING:
            return
        result = await self._measure(org_id, state) if state else {}
        async with self._units(org_id) as unit:
            await unit.store.finish_report(run, WorkStatus.READY, result, None)

    async def give_up_report(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_report(run, WorkStatus.FAILED, {}, "The app failed while measuring search.")

    async def _measure(self, org_id: UUID, state: CatalogState) -> dict[str, Any]:
        """Compares plain keywords, the rules without meaning, and the full search."""
        async with self._units(org_id) as unit:
            labelled = await unit.store.labelled_searches()
            skus = await unit.store.known_skus({sku for search in labelled for sku in search.grades})
            parsed = {s.query: await self._engine.understand(unit.store, s.query) for s in labelled}
        with_meaning = state.embedded > 0
        if with_meaning:
            await self._embed_missing(org_id, [p.text for p in parsed.values() if p.text])
        rows: list[dict[str, Any]] = []
        for search in labelled:
            relevant = relevant_grades(search, skus)
            if not relevant:
                continue
            query = parsed[search.query]
            async with self._units(org_id) as unit:
                store = unit.store
                modes = {"keyword": measure(await self._engine.baseline(store, state, search.query, DEPTH), relevant)}
                rules = await self._engine.run(store, state, query, limit=DEPTH)
                modes["rules"] = measure([r.product.sku for r in rules.results], relevant)
                if with_meaning:
                    vector = await store.query_vector(query.text) if query.text else None
                    hybrid = await self._engine.run(store, state, query, vector=vector, limit=DEPTH)
                    modes["hybrid"] = measure([r.product.sku for r in hybrid.results], relevant)
            rows.append({"query": search.query, "modes": modes})
        return {
            "queries": len(rows), "summary": average([r["modes"] for r in rows]), "rows": rows,
            "notice": None if with_meaning else NO_MEANING,
        }

    async def _embed_missing(self, org_id: UUID, texts: Sequence[str]) -> None:
        async with self._units(org_id) as unit:
            missing = [t for t in dict.fromkeys(texts) if await unit.store.query_vector(t) is None]
        for start in range(0, len(missing), EMBED_AT_ONCE):
            batch = missing[start : start + EMBED_AT_ONCE]
            vectors = await self._embedder.embed(batch)
            async with self._units(org_id) as unit:
                await unit.store.save_query_vectors(dict(zip(batch, vectors, strict=True)))
