"""Storage the catalog search needs. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.semantic_catalog_search.domain.catalog import CatalogIndex, Product
from products.semantic_catalog_search.domain.metrics import LabelledSearch
from products.semantic_catalog_search.domain.query import Filters
from products.semantic_catalog_search.domain.ranking import Match
from products.semantic_catalog_search.domain.reading import Reading


@dataclass(frozen=True)
class CatalogState:
    """`version` counts the imports that succeeded. `run` counts all imports."""

    version: int
    run: int
    importing: bool
    import_error: str | None
    products: int
    categories: int
    brands: int
    average_length: float
    embedded: int  # products that search by meaning can find
    embedding: bool  # a job is preparing the rest
    updated_by: str | None
    updated_at: datetime


@dataclass(frozen=True)
class StoredProduct:
    id: UUID
    product: Product


@dataclass(frozen=True)
class LoggedSearch:
    query: str
    times: int
    results: int
    last_at: datetime


class WorkStatus(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class StoredReading:
    id: UUID
    query: str
    version: int  # of the catalog it was checked against
    run: int
    status: WorkStatus
    reading: Reading
    error: str | None


@dataclass(frozen=True)
class Report:
    run: int
    status: WorkStatus
    result: Mapping[str, Any]
    error: str | None
    updated_at: datetime


class CatalogStore(Protocol):
    async def plan(self) -> str: ...

    # Importing
    async def state(self, *, lock: bool = False) -> CatalogState | None: ...
    async def start_import(self, upload: str, actor: str) -> int | None:
        """Keep the file for the import job and return the run. None while another import runs."""

    async def pending_upload(self, run: int) -> str | None: ...
    async def replace_products(self, index: CatalogIndex, version: int) -> None:
        """Embeddings of products whose text did not change are kept."""

    async def finish_import(self, index: CatalogIndex, version: int) -> None: ...
    async def fail_import(self, run: int, error: str) -> None: ...
    async def delete_catalog(self) -> None: ...

    # Embeddings of products
    async def start_embedding(self) -> bool:
        """False when nothing is missing or a job is already at work."""

    async def without_embedding(self, limit: int) -> list[StoredProduct]: ...
    async def save_embeddings(self, version: int, embeddings: Mapping[UUID, list[float]]) -> None: ...
    async def stop_embedding(self) -> None: ...

    # Searching
    async def words(self, stems: Collection[str]) -> dict[str, tuple[str, int]]:
        """stem -> (the word as people write it, products that have it)"""

    async def words_of_length(self, shortest: int, longest: int) -> dict[str, tuple[str, int]]: ...
    async def colors(self, wanted: Collection[str] | None = None) -> list[str]: ...
    async def brands(self, inside: str | None = None) -> list[str]:
        """All brands, or those whose name occurs in the text `inside`."""

    async def categories(self) -> list[str]: ...
    async def nearest(self, vector: Any, limit: int) -> dict[UUID, float]: ...
    async def matches(self, stems: Collection[str], near: Collection[UUID], filters: Filters) -> list[Match]: ...
    async def browse(self, filters: Filters, limit: int) -> tuple[int, list[tuple[UUID, float]]]:
        """Products that pass every filter, best rated first: how many, and the first with their ratings."""

    async def products(self, ids: Collection[UUID]) -> dict[UUID, Product]: ...
    async def known_skus(self, skus: Collection[str]) -> set[str]: ...
    async def log_search(self, query: str, results: int) -> None: ...
    async def searches(self, limit: int) -> list[LoggedSearch]: ...

    # Embeddings of searches
    async def query_vector(self, text: str) -> Any | None: ...
    async def want_query_vector(self, text: str) -> bool:
        """True when nobody asked for this text before, so a job has to embed it."""

    async def save_query_vectors(self, vectors: Mapping[str, list[float]]) -> None: ...
    async def forget_unfinished_vector(self, text: str) -> None: ...

    # Readings by Claude
    async def start_reading(self, query: str, version: int, actor: str) -> StoredReading | None:
        """None when a reading of this query is being made or is still valid."""

    async def reading(self, *, query: str | None = None, reading_id: UUID | None = None) -> StoredReading | None: ...
    async def finish_reading(
        self, reading: StoredReading, status: WorkStatus, result: Reading, error: str | None = None
    ) -> None: ...

    # Labels and quality
    async def lock_labels(self) -> None: ...
    async def label_counts(self, query: str) -> tuple[int, int, bool]:
        """Labels, labelled searches, and whether this query is one of them."""

    async def label(self, query: str, sku: str, grade: int, actor: str) -> None: ...
    async def remove_label(self, query: str, sku: str) -> None: ...
    async def labels(self, query: str) -> dict[str, int]: ...
    async def labelled_searches(self) -> list[LabelledSearch]: ...
    async def start_report(self) -> int | None:
        """None while a report is being made."""

    async def report(self) -> Report | None: ...
    async def finish_report(
        self, run: int, status: WorkStatus, result: Mapping[str, Any], error: str | None
    ) -> None: ...


class CatalogUnit(Protocol):
    @property
    def store(self) -> CatalogStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class CatalogUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[CatalogUnit]: ...
