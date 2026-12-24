"""Optional: Claude reads a search before it runs. The job checks its answer against the catalog."""

from __future__ import annotations

from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, LimitReached, NotFound, Unavailable
from products.semantic_catalog_search.domain.reading import (
    INSTRUCTIONS,
    Answer,
    Reading,
    build_prompt,
    related_stems,
    verify,
)
from products.semantic_catalog_search.domain.text import query_key

from .ports import CatalogUnits, StoredReading, WorkStatus

PRODUCT = "semantic-catalog-search"
READ_JOB = "catalog.read"
APP_FAILED = "The app failed while reading this search."


class Readings:
    def __init__(self, units: CatalogUnits, model: LanguageModel):
        self._units, self._model = units, model

    async def request(self, org_id: UUID, query: str, actor: str) -> StoredReading:
        """A reading that was made for this catalog is used again."""
        key = query_key(query)
        async with self._units(org_id) as unit:
            state = await unit.store.state()
            if state is None or not state.products:
                raise Conflict("Add a catalog first.")
            if started := await unit.store.start_reading(key, state.version, actor):
                await unit.jobs.add(READ_JOB, {"reading_id": str(started.id), "run": started.run}, org_id)
                return started
            existing = await unit.store.reading(query=key)
        if existing is None:
            raise Conflict("This reading was just removed. Try again.")
        return existing

    async def get(self, org_id: UUID, reading_id: UUID) -> StoredReading:
        async with self._units(org_id) as unit:
            reading = await unit.store.reading(reading_id=reading_id)
        if reading is None:
            raise NotFound("There is no such reading.")
        return reading

    async def run(self, org_id: UUID, reading_id: UUID, run: int) -> None:
        current = await self._current(org_id, reading_id, run)
        if current is None:
            return
        async with self._units(org_id) as unit:
            plan = await unit.store.plan()
            colors, brands = await unit.store.colors(), await unit.store.brands()
            categories = await unit.store.categories()
        try:
            answer = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                prompt=build_prompt(current.query, colors, brands, categories), schema=Answer,
            )
        except (LimitReached, Unavailable) as e:
            await self._finish(org_id, current, WorkStatus.FAILED, Reading(), e.message)
            return
        async with self._units(org_id) as unit:
            known = await unit.store.words(list(related_stems(answer).values()))
        reading = verify(answer, current.query, set(colors), brands, known)
        await self._finish(org_id, current, WorkStatus.READY, reading)

    async def give_up(self, org_id: UUID, reading_id: UUID, run: int) -> None:
        if current := await self._current(org_id, reading_id, run):
            await self._finish(org_id, current, WorkStatus.FAILED, Reading(), APP_FAILED)

    async def _current(self, org_id: UUID, reading_id: UUID, run: int) -> StoredReading | None:
        async with self._units(org_id) as unit:
            reading = await unit.store.reading(reading_id=reading_id)
        return reading if reading and reading.run == run and reading.status is WorkStatus.WORKING else None

    async def _finish(
        self, org_id: UUID, current: StoredReading, status: WorkStatus, reading: Reading, error: str | None = None
    ) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_reading(current, status, reading, error)
