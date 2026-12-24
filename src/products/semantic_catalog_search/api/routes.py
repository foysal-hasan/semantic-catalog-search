"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Query, UploadFile

from foundation.api.dependencies import PrincipalDep
from products.semantic_catalog_search.application.catalog import Catalog
from products.semantic_catalog_search.application.quality import QualityChecks
from products.semantic_catalog_search.application.readings import Readings
from products.semantic_catalog_search.application.searching import Searching, SearchOptions
from products.semantic_catalog_search.domain.metrics import LabelledSearch
from products.semantic_catalog_search.domain.query import FilterName

from .schemas import CatalogOut, LabelIn, QualityOut, QueryIn, QueryText, ReadingOut, SearchOut


@dataclass(frozen=True)
class Sample:
    catalog: bytes
    labels: list[LabelledSearch]


def build_router(
    catalog: Catalog, searching: Searching, readings: Readings, quality: QualityChecks, sample: Sample
) -> APIRouter:
    router = APIRouter(tags=["Semantic catalog search"])

    @router.get("/catalog")
    async def get_catalog(who: PrincipalDep) -> CatalogOut:
        """How many products there are, whether a file is being read, and how far search by meaning is."""
        return CatalogOut.of(await catalog.state(who.org_id))

    @router.post("/catalog", status_code=202)
    async def replace_catalog(file: Annotated[UploadFile, File()], who: PrincipalDep) -> CatalogOut:
        """A UTF-8 CSV file with `id` and `title`, and optional `description`, `category`, `brand`, `color`, `price`,
        `rating`, `stock` and `tags`. It is read in the background: read the catalog until `importing` is false."""
        await catalog.upload(who.org_id, who.actor, await file.read())
        return CatalogOut.of(await catalog.state(who.org_id))

    @router.post("/catalog/sample", status_code=202)
    async def load_sample(who: PrincipalDep) -> CatalogOut:
        """Replace the catalog with invented products and labels, to try the product with."""
        await catalog.upload_sample(who.org_id, who.actor, sample.catalog, sample.labels)
        return CatalogOut.of(await catalog.state(who.org_id))

    @router.post("/catalog/embeddings", status_code=202)
    async def embed_again(who: PrincipalDep) -> CatalogOut:
        """Continue preparing search by meaning after it stopped with an error."""
        await catalog.embed_again(who.org_id)
        return CatalogOut.of(await catalog.state(who.org_id))

    @router.delete("/catalog", status_code=204)
    async def delete_catalog(who: PrincipalDep) -> None:
        """Removes the products, labels, search history and reports."""
        await catalog.delete(who.org_id)

    @router.get("/search")
    async def search(
        who: PrincipalDep,
        q: Annotated[QueryText, Query()],
        ignore: Annotated[list[FilterName], Query(max_length=10, description="Filters to leave out")] = [],  # noqa: B006
        exact: Annotated[bool, Query(description="Do not correct typing mistakes")] = False,
        ai: Annotated[bool, Query(description="Use the reading made with POST /readings")] = False,
        record: Annotated[bool, Query(description="False for a repeat, so that the search is counted once")] = True,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> SearchOut:
        """Products for a search in plain words. Prices, ratings, colours, brands and exclusions become filters."""
        options = SearchOptions(limit, ignore, exact, ai, record)
        return SearchOut.of(q, await searching.search(who.org_id, q, options))

    @router.post("/readings", status_code=202)
    async def read_query(body: QueryIn, who: PrincipalDep) -> ReadingOut:
        """Let Claude read a search. When the reading is `ready`, searches with `ai=true` use it."""
        return ReadingOut.of(await readings.request(who.org_id, body.query, who.actor))

    @router.get("/readings/{reading_id}")
    async def get_reading(reading_id: UUID, who: PrincipalDep) -> ReadingOut:
        """One reading, with its error if Claude could not make it."""
        return ReadingOut.of(await readings.get(who.org_id, reading_id))

    @router.put("/labels", status_code=204)
    async def label(body: LabelIn, who: PrincipalDep) -> None:
        """Say how well a product answers a search. The quality report is made from these labels."""
        await quality.judge(who.org_id, who.actor, body.query, body.product_id, body.grade)

    @router.get("/quality")
    async def get_quality(who: PrincipalDep) -> QualityOut:
        """The last report, and the searches that people make: those without results first."""
        return QualityOut.of(await quality.overview(who.org_id))

    @router.post("/quality/report", status_code=202)
    async def make_report(who: PrincipalDep) -> QualityOut:
        """Measure search with your labels. This runs in the background."""
        await quality.start_report(who.org_id)
        return QualityOut.of(await quality.overview(who.org_id))

    return router
