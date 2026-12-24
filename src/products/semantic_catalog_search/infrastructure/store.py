"""Catalog search storage in Postgres. Row-level security limits every query to one organization; queries
also name `org_id`, so they use the right index and stay correct on their own."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from pgvector import Vector
from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.semantic_catalog_search.application.ports import (
    CatalogState,
    LoggedSearch,
    Report,
    StoredProduct,
    StoredReading,
    WorkStatus,
)
from products.semantic_catalog_search.domain.catalog import PRODUCT_FIELDS, CatalogIndex, IndexedProduct, Product
from products.semantic_catalog_search.domain.metrics import LabelledSearch
from products.semantic_catalog_search.domain.query import Filters
from products.semantic_catalog_search.domain.ranking import Match
from products.semantic_catalog_search.domain.reading import Reading

PRODUCT = ", ".join(PRODUCT_FIELDS)
READING = "id, query, version, run, status, result, error"
WORDS_AT_ONCE = 10_000
MAX_LOGGED = 5000
MAX_VECTORS = 5000
MAX_READINGS = 1000
FITS = """coalesce(
    (%(price_min)s::numeric IS NULL OR price >= %(price_min)s)
    AND (%(price_max)s::numeric IS NULL OR price <= %(price_max)s)
    AND (%(rating_min)s::numeric IS NULL OR rating >= %(rating_min)s) AND (NOT %(in_stock)s OR stock > 0)
    AND NOT EXISTS (SELECT FROM unnest(%(exclude)s::text[]) e WHERE e = ANY(terms) AND NOT e = ANY(unsaid)), false)"""
# "Navy Blue" and "black/white" also fit a search for one of their words.
COLOR_FITS = """(%(color)s::text[] = '{}' OR lower(color) = ANY(%(color)s::text[])
    OR regexp_split_to_array(lower(color), '[^[:alnum:]]+') && %(color)s::text[])"""
BRAND_FITS = "(%(brand)s::text[] = '{}' OR lower(brand) = ANY(%(brand)s::text[]))"


class PostgresCatalog(OrganizationStore):
    # Importing

    async def state(self, *, lock: bool = False) -> CatalogState | None:
        row = await self._one(
            f"""SELECT version, run, upload IS NOT NULL AS importing, import_error, products,
                       cardinality(categories) AS categories, cardinality(brands) AS brands, average_length,
                       embedded, embedding, updated_by, updated_at
                FROM catalog_search_catalogs WHERE org_id = %(org)s {"FOR UPDATE" if lock else ""}"""  # noqa: S608
        )
        return CatalogState(**row) if row else None

    async def start_import(self, upload: str, actor: str) -> int | None:
        row = await self._one(
            """INSERT INTO catalog_search_catalogs AS c (org_id, upload, updated_by)
               VALUES (%(org)s, %(upload)s, %(actor)s)
               ON CONFLICT (org_id) DO UPDATE SET upload = EXCLUDED.upload, run = c.run + 1, import_error = NULL,
                 updated_by = EXCLUDED.updated_by, updated_at = now()
               WHERE c.upload IS NULL RETURNING run""",
            upload=upload, actor=actor,
        )
        return row["run"] if row else None

    async def pending_upload(self, run: int) -> str | None:
        row = await self._one(
            "SELECT upload FROM catalog_search_catalogs WHERE org_id = %(org)s AND run = %(run)s", run=run
        )
        return row["upload"] if row else None

    async def replace_products(self, index: CatalogIndex, version: int) -> None:
        names = (*PRODUCT_FIELDS, "terms", "weights", "unsaid", "length", "position", "version")
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                f"""INSERT INTO catalog_search_products AS p (org_id, {", ".join(names)})
                    VALUES (%s, {", ".join(["%s"] * len(names))})
                    ON CONFLICT (org_id, sku) DO UPDATE SET {", ".join(f"{n} = EXCLUDED.{n}" for n in names)},
                      embedding = CASE WHEN (p.title, p.description, p.category, p.tags) = (EXCLUDED.title,
                        EXCLUDED.description, EXCLUDED.category, EXCLUDED.tags) THEN p.embedding END""",  # noqa: S608
                [self._product_row(p, position, version) for position, p in enumerate(index.products)],
            )
        await self._changed(
            "DELETE FROM catalog_search_products WHERE org_id = %(org)s AND version <> %(version)s", version=version
        )
        await self._changed("DELETE FROM catalog_search_words WHERE org_id = %(org)s")
        for start in range(0, len(index.words), WORDS_AT_ONCE):
            batch = index.words[start : start + WORDS_AT_ONCE]
            await self._changed(
                """INSERT INTO catalog_search_words (org_id, stem, surface, products)
                   SELECT %(org)s, * FROM unnest(%(stems)s::text[], %(surfaces)s::text[], %(products)s::int[])""",
                stems=[w.stem for w in batch], surfaces=[w.surface for w in batch],
                products=[w.products for w in batch],
            )

    def _product_row(self, indexed: IndexedProduct, position: int, version: int) -> tuple[object, ...]:
        values = [getattr(indexed.product, name) for name in PRODUCT_FIELDS]
        terms, weights = list(indexed.weights), list(indexed.weights.values())
        return self._org, *values, terms, weights, indexed.unsaid, indexed.length, position, version

    async def finish_import(self, index: CatalogIndex, version: int) -> None:
        products = [p.product for p in index.products]
        await self._changed(
            """UPDATE catalog_search_catalogs SET version = %(version)s, upload = NULL, import_error = NULL,
               products = %(products)s, average_length = %(average)s, colors = %(colors)s, brands = %(brands)s,
               categories = %(categories)s, embedding = false, updated_at = now(),
               embedded = (SELECT count(embedding) FROM catalog_search_products WHERE org_id = %(org)s)
               WHERE org_id = %(org)s""",
            version=version, products=len(products), average=index.average_length,
            colors=sorted({p.color.lower() for p in products if p.color}),
            brands=sorted({p.brand for p in products if p.brand}),
            categories=sorted({p.category for p in products if p.category}),
        )

    async def fail_import(self, run: int, error: str) -> None:
        await self._changed(
            """UPDATE catalog_search_catalogs SET upload = NULL, import_error = %(error)s, updated_at = now()
               WHERE org_id = %(org)s AND run = %(run)s AND upload IS NOT NULL""",
            run=run, error=error,
        )

    async def delete_catalog(self) -> None:
        for table in ("products", "words", "log", "vectors", "readings", "labels", "reports", "catalogs"):
            await self._changed(f"DELETE FROM catalog_search_{table} WHERE org_id = %(org)s")  # noqa: S608

    # Embeddings of products

    async def start_embedding(self) -> bool:
        return await self._changed(
            """UPDATE catalog_search_catalogs SET embedding = true
               WHERE org_id = %(org)s AND NOT embedding AND embedded < products"""
        )

    async def without_embedding(self, limit: int) -> list[StoredProduct]:
        rows = await self._all(
            f"""SELECT id, {PRODUCT} FROM catalog_search_products
                WHERE org_id = %(org)s AND embedding IS NULL ORDER BY id LIMIT %(limit)s""",  # noqa: S608
            limit=limit,
        )
        return [StoredProduct(r["id"], _product(r)) for r in rows]

    async def save_embeddings(self, version: int, embeddings: Mapping[UUID, list[float]]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """UPDATE catalog_search_products SET embedding = %s
                   WHERE org_id = %s AND id = %s AND version = %s AND embedding IS NULL""",
                [(Vector(v), self._org, key, version) for key, v in embeddings.items()],
            )
        await self._changed(
            """UPDATE catalog_search_catalogs SET embedded =
                 (SELECT count(embedding) FROM catalog_search_products WHERE org_id = %(org)s)
               WHERE org_id = %(org)s"""
        )

    async def stop_embedding(self) -> None:
        await self._changed("UPDATE catalog_search_catalogs SET embedding = false WHERE org_id = %(org)s")

    # Searching. Plans limit products per organization, so an exact scan of one organization is fast
    # and, unlike an approximate index shared by all customers, never misses its best products.

    async def words(self, stems: Collection[str]) -> dict[str, tuple[str, int]]:
        rows = await self._all(
            """SELECT stem, surface, products FROM catalog_search_words
               WHERE org_id = %(org)s AND stem = ANY(%(stems)s::text[])""",
            stems=list(stems),
        )
        return {r["stem"]: (r["surface"], r["products"]) for r in rows}

    async def words_of_length(self, shortest: int, longest: int) -> dict[str, tuple[str, int]]:
        rows = await self._all(
            """SELECT stem, surface, products FROM catalog_search_words
               WHERE org_id = %(org)s AND length(stem) BETWEEN %(shortest)s AND %(longest)s""",
            shortest=shortest, longest=longest,
        )
        return {r["stem"]: (r["surface"], r["products"]) for r in rows}

    async def colors(self, wanted: Collection[str] | None = None) -> list[str]:
        rows = await self._all(
            """SELECT c FROM catalog_search_catalogs, unnest(colors) c
               WHERE org_id = %(org)s AND (%(wanted)s::text[] IS NULL OR c = ANY(%(wanted)s::text[])) ORDER BY c""",
            wanted=None if wanted is None else list(wanted),
        )
        return [r["c"] for r in rows]

    async def brands(self, inside: str | None = None) -> list[str]:
        rows = await self._all(
            """SELECT b FROM catalog_search_catalogs, unnest(brands) b
               WHERE org_id = %(org)s AND (%(text)s::text IS NULL OR strpos(lower(%(text)s), lower(b)) > 0)
               ORDER BY b""",
            text=inside,
        )
        return [r["b"] for r in rows]

    async def categories(self) -> list[str]:
        row = await self._one("SELECT categories FROM catalog_search_catalogs WHERE org_id = %(org)s")
        return row["categories"] if row else []

    async def nearest(self, vector: Any, limit: int) -> dict[UUID, float]:
        rows = await self._all(
            """SELECT id, 1 - (embedding <=> %(vector)s) AS similarity FROM catalog_search_products
               WHERE org_id = %(org)s AND embedding IS NOT NULL ORDER BY embedding <=> %(vector)s LIMIT %(limit)s""",
            vector=vector, limit=limit,
        )
        return {r["id"]: r["similarity"] for r in rows}

    async def matches(self, stems: Collection[str], near: Collection[UUID], filters: Filters) -> list[Match]:
        wanted = sorted(stems)
        rows = await self._all(
            f"""SELECT id, position, coalesce(rating, 0)::float8 AS rating, length,
                       ARRAY(SELECT weights[array_position(terms, s)] FROM unnest(%(stems)s::text[]) s) AS found,
                       {FITS} AS fits, {COLOR_FITS} AS color_fits, {BRAND_FITS} AS brand_fits
                FROM catalog_search_products
                WHERE org_id = %(org)s AND (terms && %(stems)s::text[] OR id = ANY(%(near)s::uuid[]))""",  # noqa: S608
            stems=wanted, near=list(near), **_filter_values(filters),
        )
        return [
            Match(
                r["id"], r["position"], r["rating"], r["length"],
                {s: w for s, w in zip(wanted, r["found"], strict=True) if w is not None},
                r["fits"], r["color_fits"], r["brand_fits"],
            )
            for r in rows
        ]

    async def browse(self, filters: Filters, limit: int) -> tuple[int, list[tuple[UUID, float]]]:
        rows = await self._all(
            f"""SELECT id, coalesce(rating, 0)::float8 AS rating, count(*) OVER () AS total
                FROM catalog_search_products
                WHERE org_id = %(org)s AND {FITS} AND {COLOR_FITS} AND {BRAND_FITS}
                ORDER BY coalesce(rating, 0) DESC, position LIMIT %(limit)s""",  # noqa: S608
            limit=limit, **_filter_values(filters),
        )
        return rows[0]["total"] if rows else 0, [(r["id"], r["rating"]) for r in rows]

    async def products(self, ids: Collection[UUID]) -> dict[UUID, Product]:
        rows = await self._all(
            f"SELECT id, {PRODUCT} FROM catalog_search_products WHERE org_id = %(org)s AND id = ANY(%(ids)s::uuid[])",  # noqa: S608
            ids=list(ids),
        )
        return {r["id"]: _product(r) for r in rows}

    async def known_skus(self, skus: Collection[str]) -> set[str]:
        rows = await self._all(
            "SELECT sku FROM catalog_search_products WHERE org_id = %(org)s AND sku = ANY(%(skus)s::text[])",
            skus=list(skus),
        )
        return {r["sku"] for r in rows}

    async def log_search(self, query: str, results: int) -> None:
        row = await self._one(
            """INSERT INTO catalog_search_log AS s (org_id, query, results) VALUES (%(org)s, %(query)s, %(results)s)
               ON CONFLICT (org_id, query) DO UPDATE SET times = s.times + 1, results = EXCLUDED.results,
                 last_at = now()
               RETURNING times""",
            query=query, results=results,
        )
        if row and row["times"] == 1:
            await self._changed(
                """DELETE FROM catalog_search_log WHERE org_id = %(org)s AND query IN
                     (SELECT query FROM catalog_search_log WHERE org_id = %(org)s
                      ORDER BY last_at DESC OFFSET %(keep)s)""",
                keep=MAX_LOGGED,
            )

    async def searches(self, limit: int) -> list[LoggedSearch]:
        rows = await self._all(
            """SELECT query, times, results, last_at FROM catalog_search_log WHERE org_id = %(org)s
               ORDER BY (results = 0) DESC, times DESC, last_at DESC LIMIT %(limit)s""",
            limit=limit,
        )
        return [LoggedSearch(**r) for r in rows]

    # Embeddings of searches

    async def query_vector(self, text: str) -> Any | None:
        row = await self._one(
            """SELECT embedding, used_at < now() - interval '1 day' AS resting FROM catalog_search_vectors
               WHERE org_id = %(org)s AND text = %(text)s""",
            text=text,
        )
        if row and row["resting"]:
            await self._changed(
                "UPDATE catalog_search_vectors SET used_at = now() WHERE org_id = %(org)s AND text = %(text)s",
                text=text,
            )
        return row["embedding"] if row else None

    async def want_query_vector(self, text: str) -> bool:
        return await self._changed(
            "INSERT INTO catalog_search_vectors (org_id, text) VALUES (%(org)s, %(text)s) ON CONFLICT DO NOTHING",
            text=text,
        )

    async def save_query_vectors(self, vectors: Mapping[str, list[float]]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO catalog_search_vectors (org_id, text, embedding) VALUES (%s, %s, %s)
                   ON CONFLICT (org_id, text) DO UPDATE SET embedding = EXCLUDED.embedding, used_at = now()""",
                [(self._org, text, Vector(v)) for text, v in sorted(vectors.items())],
            )
        await self._changed(
            """DELETE FROM catalog_search_vectors WHERE org_id = %(org)s AND text IN
                 (SELECT text FROM catalog_search_vectors WHERE org_id = %(org)s
                  ORDER BY used_at DESC OFFSET %(keep)s)""",
            keep=MAX_VECTORS,
        )

    async def forget_unfinished_vector(self, text: str) -> None:
        await self._changed(
            "DELETE FROM catalog_search_vectors WHERE org_id = %(org)s AND text = %(text)s AND embedding IS NULL",
            text=text,
        )

    # Readings by Claude

    async def start_reading(self, query: str, version: int, actor: str) -> StoredReading | None:
        row = await self._one(
            f"""INSERT INTO catalog_search_readings AS r (org_id, query, version, requested_by)
                VALUES (%(org)s, %(query)s, %(version)s, %(actor)s)
                ON CONFLICT (org_id, query) DO UPDATE SET status = 'working', run = r.run + 1, error = NULL,
                  result = '{{}}', version = EXCLUDED.version, requested_by = EXCLUDED.requested_by, updated_at = now()
                WHERE r.status = 'failed' OR (r.status = 'ready' AND r.version <> EXCLUDED.version)
                RETURNING {READING}""",  # noqa: S608
            query=query, version=version, actor=actor,
        )
        if row and row["run"] == 1:
            await self._changed(
                """DELETE FROM catalog_search_readings WHERE org_id = %(org)s AND id IN (SELECT id FROM
                     catalog_search_readings WHERE org_id = %(org)s ORDER BY updated_at DESC OFFSET %(keep)s)""",
                keep=MAX_READINGS,
            )
        return _reading(row) if row else None

    async def reading(self, *, query: str | None = None, reading_id: UUID | None = None) -> StoredReading | None:
        row = await self._one(
            f"""SELECT {READING} FROM catalog_search_readings
                WHERE org_id = %(org)s AND (query = %(query)s OR id = %(id)s::uuid)""",  # noqa: S608
            query=query, id=reading_id,
        )
        return _reading(row) if row else None

    async def finish_reading(
        self, reading: StoredReading, status: WorkStatus, result: Reading, error: str | None = None
    ) -> None:
        await self._changed(
            """UPDATE catalog_search_readings SET status = %(status)s, result = %(result)s, error = %(error)s,
               updated_at = now() WHERE org_id = %(org)s AND id = %(id)s AND run = %(run)s AND status = 'working'""",
            id=reading.id, run=reading.run, status=status.value, error=error, result=Jsonb(_reading_json(result)),
        )

    # Labels and quality

    async def lock_labels(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('catalog-labels:' || %(org)s::text, 0))")

    async def label_counts(self, query: str) -> tuple[int, int, bool]:
        row = await self._one(
            """SELECT count(*) AS labels, count(DISTINCT query) AS searches,
                      coalesce(bool_or(query = %(query)s), false) AS known
               FROM catalog_search_labels WHERE org_id = %(org)s""",
            query=query,
        )
        return (row["labels"], row["searches"], row["known"]) if row else (0, 0, False)

    async def label(self, query: str, sku: str, grade: int, actor: str) -> None:
        await self._changed(
            """INSERT INTO catalog_search_labels (org_id, query, sku, grade, labelled_by)
               VALUES (%(org)s, %(query)s, %(sku)s, %(grade)s, %(actor)s)
               ON CONFLICT (org_id, query, sku) DO UPDATE SET grade = EXCLUDED.grade,
                 labelled_by = EXCLUDED.labelled_by, labelled_at = now()""",
            query=query, sku=sku, grade=grade, actor=actor,
        )

    async def remove_label(self, query: str, sku: str) -> None:
        await self._changed(
            "DELETE FROM catalog_search_labels WHERE org_id = %(org)s AND query = %(query)s AND sku = %(sku)s",
            query=query, sku=sku,
        )

    async def labels(self, query: str) -> dict[str, int]:
        rows = await self._all(
            "SELECT sku, grade FROM catalog_search_labels WHERE org_id = %(org)s AND query = %(query)s", query=query
        )
        return {r["sku"]: r["grade"] for r in rows}

    async def labelled_searches(self) -> list[LabelledSearch]:
        rows = await self._all(
            """SELECT query, jsonb_object_agg(sku, grade) AS grades FROM catalog_search_labels
               WHERE org_id = %(org)s GROUP BY query ORDER BY query"""
        )
        return [LabelledSearch(**r) for r in rows]

    async def start_report(self) -> int | None:
        row = await self._one(
            """INSERT INTO catalog_search_reports AS r (org_id) VALUES (%(org)s)
               ON CONFLICT (org_id) DO UPDATE SET run = r.run + 1, status = 'working', error = NULL, updated_at = now()
               WHERE r.status <> 'working' RETURNING run"""
        )
        return row["run"] if row else None

    async def report(self) -> Report | None:
        row = await self._one(
            "SELECT run, status, result, error, updated_at FROM catalog_search_reports WHERE org_id = %(org)s"
        )
        if row is None:
            return None
        values: Row = row | {"status": WorkStatus(row["status"])}
        return Report(**values)

    async def finish_report(self, run: int, status: WorkStatus, result: Mapping[str, Any], error: str | None) -> None:
        await self._changed(
            """UPDATE catalog_search_reports SET status = %(status)s, result = %(result)s, error = %(error)s,
               updated_at = now() WHERE org_id = %(org)s AND run = %(run)s AND status = 'working'""",
            run=run, status=status.value, result=Jsonb(dict(result)), error=error,
        )


def _product(row: Row) -> Product:
    return Product(**{name: row[name] for name in PRODUCT_FIELDS})


def _filter_values(filters: Filters) -> dict[str, object]:
    return {
        "price_min": filters.price_min, "price_max": filters.price_max, "rating_min": filters.rating_min,
        "in_stock": filters.in_stock, "color": list(filters.color), "brand": [b.lower() for b in filters.brand],
        "exclude": list(filters.exclude),
    }


def _reading_json(reading: Reading) -> dict[str, Any]:
    filters = reading.filters
    return {
        "price_min": None if filters.price_min is None else str(filters.price_min),
        "price_max": None if filters.price_max is None else str(filters.price_max),
        "color": list(filters.color), "brand": list(filters.brand), "terms": reading.terms, "dropped": reading.dropped,
    }


def _reading(row: Row) -> StoredReading:
    result = row["result"]
    low, high = (Decimal(v) if (v := result.get(name)) else None for name in ("price_min", "price_max"))
    filters = Filters(
        price_min=low, price_max=high, color=tuple(result.get("color", [])), brand=tuple(result.get("brand", []))
    )
    reading = Reading(filters, result.get("terms", []), result.get("dropped", []))
    values: Row = row | {"status": WorkStatus(row["status"]), "reading": reading}
    del values["result"]
    return StoredReading(**values)


@dataclass(frozen=True)
class CatalogSession:
    store: PostgresCatalog
    jobs: PostgresJobs


class PostgresCatalogUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[CatalogSession]:
        async with self._database.transaction(org_id) as connection:
            yield CatalogSession(PostgresCatalog(connection, org_id), PostgresJobs(connection))
