"""Connects the parts of the catalog search and hands them to the service."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import Sample, build_router
from .application.catalog import EMBED_JOB, IMPORT_JOB, Catalog
from .application.quality import REPORT_JOB, QualityChecks
from .application.readings import PRODUCT, READ_JOB, Readings
from .application.searching import QUERY_JOB, Searching
from .domain.metrics import LabelledSearch
from .domain.ranking import Concepts
from .infrastructure.store import PostgresCatalogUnits

DATA = Path(__file__).parent / "data"


def load_concepts() -> Concepts:
    return Concepts(_json("concepts.json")["concepts"])


def load_sample() -> Sample:
    labels = [LabelledSearch(s["query"], s["relevant"]) for s in _json("sample_judgments.json")["queries"]]
    return Sample((DATA / "sample_catalog.csv").read_bytes(), labels)


def create(services: Services) -> ProductModule:
    units = PostgresCatalogUnits(services.database)
    catalog = Catalog(units, services.embedder)
    searching = Searching(units, services.embedder, load_concepts())
    readings = Readings(units, services.model)
    quality = QualityChecks(units, services.embedder, searching.engine)

    async def import_file(job: Job) -> None:
        await catalog.run_import(_org(job), job.payload["run"])

    async def import_failed(job: Job) -> None:
        await catalog.fail_import(_org(job), job.payload["run"])

    async def embed(job: Job) -> None:
        await catalog.run_embedding(_org(job), job.payload["version"])

    async def embed_failed(job: Job) -> None:
        await catalog.give_up_embedding(_org(job), job.payload["version"])

    async def embed_query(job: Job) -> None:
        await searching.embed_query(_org(job), job.payload["text"])

    async def query_failed(job: Job) -> None:
        await searching.give_up_query(_org(job), job.payload["text"])

    async def read(job: Job) -> None:
        await readings.run(_org(job), UUID(job.payload["reading_id"]), job.payload["run"])

    async def read_failed(job: Job) -> None:
        await readings.give_up(_org(job), UUID(job.payload["reading_id"]), job.payload["run"])

    async def report(job: Job) -> None:
        await quality.run_report(_org(job), job.payload["run"])

    async def report_failed(job: Job) -> None:
        await quality.give_up_report(_org(job), job.payload["run"])

    return ProductModule(
        slug=PRODUCT,
        name="Semantic catalog search",
        summary="Product search for your shop that understands meaning, prices, colours and typing mistakes.",
        router=build_router(catalog, searching, readings, quality, load_sample()),
        jobs={
            IMPORT_JOB: import_file, EMBED_JOB: embed, QUERY_JOB: embed_query, READ_JOB: read, REPORT_JOB: report
        },
        failed_jobs={
            IMPORT_JOB: import_failed, EMBED_JOB: embed_failed, QUERY_JOB: query_failed, READ_JOB: read_failed,
            REPORT_JOB: report_failed,
        },
    )


def _json(name: str) -> Any:
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def _org(job: Job) -> UUID:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id
