"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from foundation.api.text import Text, no_null_bytes
from products.semantic_catalog_search.application.ports import CatalogState, StoredReading, WorkStatus
from products.semantic_catalog_search.application.quality import Quality
from products.semantic_catalog_search.application.searching import Answer, Meaning, Result
from products.semantic_catalog_search.domain.query import FilterName

NOTICES = {
    Meaning.PENDING: "Results by meaning are being prepared for this search. Search again in a moment to see them.",
    Meaning.NOT_READY: "Search by meaning is not ready, so only words and the thesaurus were used.",
}


QueryText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200), AfterValidator(no_null_bytes)
]


class FromAttributes(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class CatalogOut(FromAttributes):
    products: int = 0
    categories: int = 0
    brands: int = 0
    importing: bool = False
    import_error: str | None = Field(default=None, description="Why the last file was refused. The old catalog stays.")
    embedded: int = Field(default=0, description="Products that search by meaning can find")
    embedding: bool = Field(default=False, description="True while the rest is being prepared")
    updated_by: str | None = None
    updated_at: datetime | None = None

    @classmethod
    def of(cls, state: CatalogState | None) -> CatalogOut:
        return cls.model_validate(state) if state else cls()


class ProductOut(BaseModel):
    id: str = Field(description="The id in your catalog file")
    title: str
    description: str
    category: str
    brand: str
    color: str
    price: Decimal | None
    rating: float | None
    stock: float | None
    tags: str


class ResultOut(BaseModel):
    product: ProductOut
    score: float
    matched: list[str] = Field(description="Words of the search as this product writes them")
    concepts: list[str] = Field(description="Thesaurus entries that led to this product")
    similarity: float | None = Field(description="Closeness in meaning, when that is a reason for this result")

    @classmethod
    def of(cls, result: Result) -> ResultOut:
        values = vars(result.product)
        reasons = result.reasons
        return cls(
            product=ProductOut(id=values["sku"], **{k: v for k, v in values.items() if k != "sku"}),
            score=result.score, matched=reasons.matched, concepts=reasons.concepts, similarity=reasons.similarity,
        )


class FiltersOut(FromAttributes):
    price_min: Decimal | None
    price_max: Decimal | None
    rating_min: float | None
    in_stock: bool
    color: list[str]
    brand: list[str]
    exclude: list[str]


class SearchOut(BaseModel):
    query: str
    meaning: Meaning = Field(description="`pending` means that a repeated search will also find products by meaning")
    notice: str | None
    filters: FiltersOut
    corrections: dict[str, str]
    relaxed: list[FilterName] = Field(description="Filters left out because nothing matched them")
    expansions: dict[str, list[str]]
    dropped: list[str] = Field(description="Parts of Claude's reading that failed the check")
    total: int
    results: list[ResultOut]
    labels: dict[str, int]

    @classmethod
    def of(cls, query: str, answer: Answer) -> SearchOut:
        found = answer.found
        return cls(
            query=query, meaning=answer.meaning, notice=NOTICES.get(answer.meaning),
            filters=FiltersOut.model_validate(found.filters), corrections=found.parsed.corrections,
            relaxed=list(found.relaxed), expansions=found.expansions, dropped=list(answer.dropped), total=found.total,
            results=[ResultOut.of(r) for r in found.results], labels=answer.labels,
        )


class QueryIn(BaseModel):
    query: QueryText


class ReadingOut(BaseModel):
    id: UUID
    query: str
    status: WorkStatus
    filters: FiltersOut
    terms: list[str]
    dropped: list[str] = Field(description="Parts of Claude's answer that failed the check, and why")
    error: str | None

    @classmethod
    def of(cls, stored: StoredReading) -> ReadingOut:
        reading = stored.reading
        return cls(
            id=stored.id, query=stored.query, status=stored.status, error=stored.error,
            filters=FiltersOut.model_validate(reading.filters), terms=reading.terms, dropped=reading.dropped,
        )


class LabelIn(BaseModel):
    query: QueryText
    product_id: Text = Field(min_length=1, max_length=100)
    grade: Literal[0, 1, 2] | None = Field(description="2 right, 1 acceptable, 0 wrong, null removes the label")


class Scores(BaseModel):
    ndcg: float
    mrr: float
    recall: float
    zero: float


type ByMode = dict[Literal["keyword", "rules", "hybrid"], Scores]


class SearchScores(BaseModel):
    query: str
    modes: ByMode


class ReportOut(BaseModel):
    status: WorkStatus
    error: str | None
    updated_at: datetime
    queries: int = 0
    notice: str | None = None
    summary: ByMode = {}
    rows: list[SearchScores] = []


class LoggedSearchOut(FromAttributes):
    query: str
    times: int
    results: int
    last_at: datetime


class QualityOut(BaseModel):
    labelled_searches: int
    report: ReportOut | None
    searches: list[LoggedSearchOut] = Field(description="Searches without results first, then the most frequent")

    @classmethod
    def of(cls, quality: Quality) -> QualityOut:
        report = quality.report
        return cls(
            labelled_searches=quality.labelled_searches,
            report=ReportOut(status=report.status, error=report.error, updated_at=report.updated_at, **report.result)
            if report else None,
            searches=[LoggedSearchOut.model_validate(s) for s in quality.searches],
        )
