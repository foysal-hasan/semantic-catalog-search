from dataclasses import replace
from decimal import Decimal

import pytest

from foundation.domain.errors import InvalidInput
from products.semantic_catalog_search.domain.catalog import build_index, parse_catalog
from products.semantic_catalog_search.domain.metrics import (
    LabelledSearch,
    average,
    measure,
    ndcg,
    recall,
    reciprocal_rank,
    relevant_grades,
)
from products.semantic_catalog_search.domain.query import FilterName, Filters, Vocabulary, parse
from products.semantic_catalog_search.domain.reading import Answer, verify
from products.semantic_catalog_search.domain.text import correct, distance, stem
from products.semantic_catalog_search.module import load_concepts, load_sample

INDEX = build_index(parse_catalog(load_sample().catalog.decode()))
PRODUCTS = [p.product for p in INDEX.products]
VOCABULARY = Vocabulary(
    {w.stem: w.products for w in INDEX.words}, {w.stem: w.surface for w in INDEX.words},
    {p.color.lower() for p in PRODUCTS}, sorted({p.brand for p in PRODUCTS}), load_concepts().words,
)


def given(filters: Filters) -> dict[str, object]:
    return {name: value for name, value in vars(filters).items() if value}


def test_stem_and_distance() -> None:
    assert stem("jackets") == stem("jacket") and stem("batteries") == "battery" and stem("glass") == "glass"
    assert distance("jakcet", "jacket", 2) == 1
    assert distance("tent", "blanket", 2) == 3
    assert correct("backpak", {"backpack": 3}) == "backpack"
    assert correct("jakcet", {"jacket": 3, "packet": 9}) == "jacket"
    assert correct("tet", {"tent": 1}) is None


@pytest.mark.parametrize("query,expected", [
    ("jacket under $100", {"price_max": 100}), ("mug between 10 and 20", {"price_min": 10, "price_max": 20}),
    ("dumbbell under 20 kg", {}), ("tent for 2 people", {}), ("pan around 50", {"price_min": 40, "price_max": 60}),
    ("lamp 4.5 stars", {"rating_min": Decimal("4.5")}),
    ("grey blanket in stock", {"in_stock": True, "color": ("grey",)}), ("gray blanket", {"color": ("grey",)}),
    ("kestrel knife", {"brand": ("Kestrel",)}), ("jacket not down", {"exclude": ("down",)}),
    ("sleep without waking up", {}), ("bag under 100kg", {}), ("tent under $1,500", {"price_max": 1500}),
    ("dumbbell under 20 lbs", {}), ("toy for kids over 3 years", {}), ("bag up to 50% recycled", {}),
    ("jacket not wool or down", {"exclude": ("wool", "down")}), ("blanket without waking or wool", {}),
    ("tent under 1,5", {}), ("sofa between 1,000 and 2,000", {"price_min": 1000, "price_max": 2000}),
])
def test_filters_are_read_from_the_sentence(query: str, expected: dict[str, object]) -> None:
    assert given(parse(query, VOCABULARY).filters) == expected


def test_a_currency_after_the_number_is_not_a_search_word() -> None:
    parsed = parse("mug under 30 dollars", VOCABULARY)
    assert parsed.terms == ["mug"] and parsed.filters.price_max == 30


def test_a_colour_of_the_catalog_wins_over_its_alias() -> None:
    def colors(query: str, *known: str) -> tuple[str, ...]:
        return parse(query, replace(VOCABULARY, colors=set(known))).filters.color

    assert colors("cream jacket", "cream", "beige") == ("cream",) and colors("cream jacket", "beige") == ("beige",)
    assert colors("grey mug", "gray") == ("gray",) and set(colors("gray mug", "gray", "grey")) == {"gray", "grey"}


def test_a_file_with_semicolons_gets_a_useful_message() -> None:
    with pytest.raises(InvalidInput, match="commas"):
        parse_catalog("id;title;price\n1;Mug;4,50\n")


def test_typing_mistakes_are_corrected_unless_switched_off() -> None:
    assert parse("insulatd mug", VOCABULARY).corrections == {"insulatd": "insulated"}
    exact = parse("insulatd mug", VOCABULARY, exact=True)
    assert exact.corrections == {} and exact.text == "insulatd mug"


def test_filters_can_be_ignored_and_completed() -> None:
    filters = Filters(price_max=Decimal(9), color=("red",))
    assert filters.without([FilterName.COLOR]) == Filters(price_max=Decimal(9))
    other = Filters(price_max=Decimal(5), brand=("Arc",))
    assert filters.completed_by(other) == Filters(price_max=Decimal(9), color=("red",), brand=("Arc",))


def test_negated_words_are_not_what_a_product_has() -> None:
    [product] = build_index(parse_catalog("id,title,description\n1,Vest,No wool. Leather free. Soft down")).products
    assert {"wool", "leather"} <= set(product.unsaid) and "down" not in product.unsaid


@pytest.mark.parametrize("bad", [
    "title\nx", "id,title\n1,", "id,title\n1,a\n1,b", "id,title,price\n1,a,cheap", "id,title\n", "id,title\n1,a\x00",
    "id,title,rating\n1,a,11", "id,title,price\n1,a," + "9" * 400, "id,title\n1," + "a" * 301,
    'id,title\n1,"' + "a" * 200_000 + '"',
])
def test_bad_catalog_files_are_refused_with_a_reason(bad: str) -> None:
    with pytest.raises(InvalidInput):
        parse_catalog(bad)


def test_other_column_names_are_understood() -> None:
    [product] = parse_catalog("sku,name,colour,price\n1,Mug,Red,$4.20\n")
    assert (product.sku, product.color, product.price) == ("1", "Red", Decimal("4.20"))


def test_a_reading_is_checked_against_the_catalog() -> None:
    def check(query: str, **answer: object) -> tuple[Filters, list[str], list[str]]:
        empty = {"colors": [], "brands": [], "price_min": None, "price_max": None, "related_words": []}
        found = verify(
            Answer.model_validate(empty | answer), query, VOCABULARY.colors, VOCABULARY.brands, VOCABULARY.counts
        )
        return found.filters, found.terms, found.dropped

    filters, terms, dropped = check(
        "algo rojo por menos de 30", colors=["red", "pink"], brands=["Nike", "kestrel"], price_max=30,
        related_words=["mugs", "unicorn"],
    )
    assert given(filters) == {"color": ("red",), "brand": ("Kestrel",), "price_max": 30}
    assert terms == ["mug"] and len(dropped) == 3
    filters, _, dropped = check("cheap mug", price_max=15)
    assert not filters and "15" in dropped[0]


def test_relevance_measures() -> None:
    assert ndcg(["a", "b"], {"a": 2}) == 1 and 0 < ndcg(["b", "a"], {"a": 2}) < 1
    assert reciprocal_rank(["b", "a"], {"a": 1}) == 0.5 and recall(["b"], {"a": 1, "b": 1}) == 0.5
    assert relevant_grades(LabelledSearch("x", {"a": 2, "gone": 2, "wrong": 0}), {"a", "wrong"}) == {"a": 2}
    rows = [{"rules": measure(["a"], {"a": 1})}, {"rules": measure([], {"a": 1})}]
    assert average(rows)["rules"] == {"ndcg": 0.5, "mrr": 0.5, "recall": 0.5, "zero": 0.5} and average([]) == {}
