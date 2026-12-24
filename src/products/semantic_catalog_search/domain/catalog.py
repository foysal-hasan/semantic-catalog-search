"""Reading a catalog file, and turning its products into searchable words."""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, fields
from decimal import Decimal

from foundation.domain.errors import InvalidInput

from .text import stem, tokens, words

LENGTHS = {
    "id": 100, "title": 300, "description": 5000, "category": 100, "brand": 100, "color": 100, "tags": 1000
}
HIGHEST = {"price": Decimal(1_000_000_000), "rating": Decimal(5), "stock": Decimal(1_000_000_000)}
ALIASES = {"colour": "color", "name": "title", "sku": "id"}
FIELD_WEIGHTS = {"title": 3.0, "tags": 2.0, "category": 1.5, "brand": 1.0, "color": 1.0, "description": 1.0}
NEGATIONS = {"no", "without", "not", "non"}


@dataclass(frozen=True)
class Product:
    sku: str
    title: str
    description: str
    category: str
    brand: str
    color: str
    price: Decimal | None
    rating: Decimal | None
    stock: Decimal | None
    tags: str

    @property
    def text(self) -> str:
        """What the embedding model reads."""
        return f"{self.title}. {self.description} {self.category}. {self.tags.replace(',', ', ')}"

    def field(self, name: str) -> str:
        return str(getattr(self, name))


PRODUCT_FIELDS = tuple(f.name for f in fields(Product))


@dataclass(frozen=True)
class IndexedProduct:
    product: Product
    weights: dict[str, float]  # stem -> weight, higher for words in the title
    unsaid: list[str]  # stems that appear only as "no wool" or "wool free", or only in the brand
    length: float


@dataclass(frozen=True)
class Word:
    stem: str
    surface: str  # the word as people write it
    products: int


@dataclass(frozen=True)
class CatalogIndex:
    products: Sequence[IndexedProduct]
    words: Sequence[Word]
    average_length: float


def parse_catalog(text: str) -> list[Product]:
    if "\x00" in text:
        raise InvalidInput("This is not a text file.")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    try:
        header = [(h or "").strip().lower() for h in reader.fieldnames or []]
        reader.fieldnames = [ALIASES[h] if h in ALIASES and ALIASES[h] not in header else h for h in header]
        missing = {"id", "title"} - set(reader.fieldnames)
        if missing and len(header) == 1 and re.search(r"[;\t]", header[0]):
            raise InvalidInput("The columns are not separated by commas. Export the file as CSV with commas.")
        if missing:
            raise InvalidInput(f"The catalog needs these columns: {', '.join(sorted(missing))}.")
        products: dict[str, Product] = {}
        for number, row in enumerate(reader, 2):
            product = _product(row, f"Row {number}")
            if product is None:
                continue
            if product.sku in products:
                raise InvalidInput(f"Row {number}: id {product.sku} is repeated.")
            products[product.sku] = product
    except csv.Error as e:
        raise InvalidInput(f"The file is not valid CSV: {e}.") from e
    if not products:
        raise InvalidInput("The catalog has no products.")
    return list(products.values())


def _product(row: dict[str, str | None], where: str) -> Product | None:
    texts = {name: (row.get(name) or "").strip() for name in LENGTHS}
    numbers = {name: (row.get(name) or "").strip() for name in HIGHEST}
    if not any(texts.values()) and not any(numbers.values()):
        return None
    if not texts["id"] or not texts["title"]:
        raise InvalidInput(f"{where}: id and title cannot be empty.")
    for name, value in texts.items():
        if len(value) > LENGTHS[name]:
            raise InvalidInput(f"{where}: {name} is longer than {LENGTHS[name]} characters.")
    return Product(
        sku=texts.pop("id"), **texts,
        price=_number(numbers["price"], "price", where), rating=_number(numbers["rating"], "rating", where),
        stock=_number(numbers["stock"], "stock", where),
    )


def _number(value: str, name: str, where: str) -> Decimal | None:
    if not value:
        return None
    cleaned = re.sub(r"[$€£\s]", "", value)
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)?", cleaned):
        raise InvalidInput(f"{where} {name}: “{value[:40]}” is not a plain number. Write it like 1299.50.")
    number = Decimal(cleaned)
    if number > HIGHEST[name]:
        raise InvalidInput(f"{where} {name}: the highest value is {HIGHEST[name]}.")
    return number


def build_index(products: Sequence[Product]) -> CatalogIndex:
    indexed, counts, surface = [], Counter[str](), dict[str, str]()
    for product in products:
        weights: Counter[str] = Counter()
        for name, weight in FIELD_WEIGHTS.items():
            for word in words(product.field(name)):
                surface.setdefault(stem(word), word)
            for token in tokens(product.field(name)):
                weights[token] += weight  # type: ignore[assignment]
        counts.update(weights.keys())
        said = _said(product)
        unsaid = [t for t in weights if t not in said]
        indexed.append(IndexedProduct(product, dict(weights), unsaid, sum(weights.values())))
    average = sum(p.length for p in indexed) / max(len(indexed), 1)
    return CatalogIndex(indexed, [Word(s, surface[s], n) for s, n in counts.items()], average or 1)


def _said(product: Product) -> set[str]:
    """Stems the product really has, ignoring "no wool", "without wool" and "wool free"."""
    said = set()
    for name in ("title", "tags", "description", "category", "color"):
        found = words(product.field(name))
        for i, word in enumerate(found):
            negated = i > 0 and found[i - 1] in NEGATIONS
            free = i + 1 < len(found) and found[i + 1] == "free"
            if not negated and not free:
                said.add(stem(word))
    return said
