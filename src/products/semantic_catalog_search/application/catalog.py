"""Replacing the catalog and preparing it for search. Both run in the background."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import UUID

from foundation.application.ports import Embedder
from foundation.domain.errors import Conflict, InvalidInput, NotFound
from foundation.domain.plans import PLANS
from products.semantic_catalog_search.domain.catalog import CatalogIndex, build_index, parse_catalog
from products.semantic_catalog_search.domain.metrics import LabelledSearch
from products.semantic_catalog_search.domain.text import query_key

from .ports import CatalogState, CatalogUnits

IMPORT_JOB = "catalog.import"
EMBED_JOB = "catalog.embed"
EMBED_AT_ONCE = 64  # The model serves one call at a time, so searches wait for at most one batch.
BATCHES_PER_JOB = 8
APP_FAILED = "The app failed while reading this file. Try again, or contact support."


class Catalog:
    def __init__(self, units: CatalogUnits, embedder: Embedder):
        self._units, self._embedder = units, embedder

    async def state(self, org_id: UUID) -> CatalogState | None:
        async with self._units(org_id) as unit:
            return await unit.store.state()

    async def upload(self, org_id: UUID, actor: str, data: bytes) -> None:
        """The old catalog stays searchable until the new one is ready."""
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise InvalidInput("This file is not UTF-8 text. Export it as “CSV UTF-8”.") from e
        if not text.strip() or "\x00" in text:
            raise InvalidInput("This file is empty or not a text file.")
        async with self._units(org_id) as unit:
            run = await unit.store.start_import(text, actor)
            if run is None:
                raise Conflict("Another catalog is being imported. Wait until it is done.")
            await unit.jobs.add(IMPORT_JOB, {"run": run}, org_id)

    async def upload_sample(self, org_id: UUID, actor: str, data: bytes, labels: Sequence[LabelledSearch]) -> None:
        await self.upload(org_id, actor, data)
        async with self._units(org_id) as unit:
            for search in labels:
                for sku, grade in search.grades.items():
                    await unit.store.label(query_key(search.query), sku, grade, actor)

    async def delete(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if await unit.store.state(lock=True) is None:
                raise NotFound("There is no catalog.")
            await unit.store.delete_catalog()

    async def run_import(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            upload = await unit.store.pending_upload(run)
        if upload is None:
            return
        try:
            index = await asyncio.to_thread(lambda: build_index(parse_catalog(upload)))
            await self._replace(org_id, run, index)
        except InvalidInput as e:
            await self.fail_import(org_id, run, e.message)

    async def _replace(self, org_id: UUID, run: int, index: CatalogIndex) -> None:
        async with self._units(org_id) as unit:
            state = await unit.store.state(lock=True)
            if state is None or not state.importing or state.run != run:
                return
            limit = PLANS[await unit.store.plan()].storage_items
            if len(index.products) > limit:
                raise InvalidInput(
                    f"Your plan includes {limit:,} products and this file has {len(index.products):,}. "
                    "Remove products or upgrade."
                )
            version = state.version + 1
            await unit.store.replace_products(index, version)
            await unit.store.finish_import(index, version)
            if await unit.store.start_embedding():
                await unit.jobs.add(EMBED_JOB, {"version": version}, org_id)

    async def fail_import(self, org_id: UUID, run: int, error: str = APP_FAILED) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail_import(run, error)

    async def embed_again(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            state = await unit.store.state(lock=True)
            if state is None or not state.products:
                raise NotFound("There is no catalog.")
            if not await unit.store.start_embedding():
                raise Conflict("Search by meaning is ready or already being prepared.")
            await unit.jobs.add(EMBED_JOB, {"version": state.version}, org_id)

    async def run_embedding(self, org_id: UUID, version: int) -> None:
        """Embeds part of the catalog, then hands over to a new job so that other customers get their turn."""
        for _ in range(BATCHES_PER_JOB):
            async with self._units(org_id) as unit:
                state = await unit.store.state()
                waiting = await unit.store.without_embedding(EMBED_AT_ONCE)
            if state is None or state.version != version:
                return  # A newer import started its own job.
            if not waiting:
                break
            vectors = await self._embedder.embed([p.product.text for p in waiting])
            async with self._units(org_id) as unit:
                embeddings = {p.id: v for p, v in zip(waiting, vectors, strict=True)}
                await unit.store.save_embeddings(version, embeddings)
        async with self._units(org_id) as unit:
            state = await unit.store.state(lock=True)
            if state is None or state.version != version:
                return
            if state.embedded < state.products:
                await unit.jobs.add(EMBED_JOB, {"version": version}, org_id)
            else:
                await unit.store.stop_embedding()

    async def give_up_embedding(self, org_id: UUID, version: int) -> None:
        async with self._units(org_id) as unit:
            state = await unit.store.state(lock=True)
            if state and state.version == version:
                await unit.store.stop_embedding()
