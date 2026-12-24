"""Relevance of results for searches that people labelled. Grades: 2 right, 1 acceptable, 0 wrong."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

MEASURES = ("ndcg", "mrr", "recall", "zero")


@dataclass(frozen=True)
class LabelledSearch:
    query: str
    grades: Mapping[str, int]  # product id in the catalog -> grade


def ndcg(ranked: Sequence[str], relevant: Mapping[str, int], k: int = 10) -> float:
    def gain(grades: Sequence[int]) -> float:
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(grades))

    ideal = gain(sorted(relevant.values(), reverse=True)[:k])
    return gain([relevant.get(x, 0) for x in ranked[:k]]) / ideal if ideal else 0.0


def reciprocal_rank(ranked: Sequence[str], relevant: Mapping[str, int]) -> float:
    return next((1 / (i + 1) for i, x in enumerate(ranked) if relevant.get(x, 0) > 0), 0.0)


def recall(ranked: Sequence[str], relevant: Mapping[str, int], k: int = 10) -> float:
    wanted = {x for x, g in relevant.items() if g > 0}
    return len(wanted & set(ranked[:k])) / len(wanted) if wanted else 0.0


def relevant_grades(search: LabelledSearch, skus: Collection[str]) -> dict[str, int]:
    """Products that left the catalog cannot be found, so they do not count."""
    return {sku: grade for sku, grade in search.grades.items() if grade > 0 and sku in skus}


def measure(ranked: Sequence[str], relevant: Mapping[str, int]) -> dict[str, float]:
    return {
        "ndcg": round(ndcg(ranked, relevant), 3), "mrr": round(reciprocal_rank(ranked, relevant), 3),
        "recall": round(recall(ranked, relevant), 3), "zero": float(not ranked),
    }


def average(rows: Sequence[Mapping[str, Mapping[str, float]]]) -> dict[str, dict[str, float]]:
    """`rows` hold measures by search mode, one row for each search."""
    if not rows:
        return {}
    return {mode: {m: round(sum(r[mode][m] for r in rows) / len(rows), 3) for m in MEASURES} for mode in rows[0]}
