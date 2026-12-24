import asyncio
import threading
from typing import Any

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.semantic_catalog_search.application import catalog, quality, searching
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/semantic-catalog-search"
TABLES = ("catalogs", "products", "words", "log", "vectors", "readings", "labels", "reports")
READING = {"colors": ["red"], "brands": ["Nike"], "price_min": None, "price_max": 30, "related_words": ["insulated"]}


async def upload(client: httpx.AsyncClient, csv: str | bytes) -> httpx.Response:
    data = csv.encode() if isinstance(csv, str) else csv
    return await client.post(f"{BASE}/catalog", files={"file": ("catalog.csv", data, "text/csv")})


async def shop(world: World, email: str = "sam@example.com") -> httpx.AsyncClient:
    client = await world.sign_up(email, email)
    assert (await client.post(f"{BASE}/catalog/sample")).status_code == 202
    await world.work()
    return client


async def find(client: httpx.AsyncClient, q: str, **params: Any) -> dict[str, Any]:
    response = await client.get(f"{BASE}/search", params={"q": q, **params})
    assert response.status_code == 200, response.text
    return response.json()


def ids(found: dict[str, Any]) -> list[str]:
    return [r["product"]["id"] for r in found["results"]]


async def test_meaning_joins_the_second_search(world: World) -> None:
    client = await shop(world)
    state = (await client.get(f"{BASE}/catalog")).json()
    assert (state["products"], state["embedded"], state["embedding"], state["importing"]) == (64, 64, False, False)
    q = "steel vacuum flask double wall stainless coffee hot hiking"
    first = await find(client, q.upper())
    assert first["meaning"] == "pending" and "being prepared" in first["notice"] and ids(first)[0] == "P01"
    assert all(r["similarity"] is None for r in first["results"])
    await find(client, q)
    assert (await world.services.jobs.waiting())[0] == 1  # One job, however often people search.
    await world.work()
    second = await find(client, q)
    assert second["meaning"] == "used" and second["notice"] is None
    assert ids(second)[0] == "P01" and second["results"][0]["similarity"] >= 0.62
    assert (await client.get(f"{BASE}/quality")).json()["searches"][0]["times"] == 3


async def test_filters_and_reasons(world: World) -> None:
    client = await shop(world)
    found = await find(client, "waterproof jacket under $100")
    assert ids(found)[0] == "P15" and all(float(r["product"]["price"]) <= 100 for r in found["results"])
    assert found["results"][0]["matched"] == ["waterproof", "jacket"] and found["filters"]["price_max"] == "100"
    assert "P14" in ids(await find(client, "waterproof jacket under $100", ignore="price_max"))
    assert "P16" not in ids(await find(client, "winter jacket not down"))
    assert "P45" not in ids(await find(client, "coffee grinder in stock"))
    relaxed = await find(client, "orange tent")
    assert relaxed["relaxed"] == ["color"] and set(ids(relaxed)[:2]) == {"P28", "P29"}
    assert (await find(client, "tent under $20"))["total"] == 0
    assert "running shoes" in (await find(client, "sneakers"))["results"][0]["concepts"]
    assert (await find(client, "backpak", exact=True))["total"] == 0
    assert (await find(client, "insulatd mug"))["corrections"] == {"insulatd": "insulated"}


async def test_typing_mistakes_are_looked_up_outside_the_event_loop(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, threads, parse = await shop(world), [], searching.parse

    def watched(*args: Any) -> Any:
        threads.append(threading.current_thread())
        return parse(*args)

    monkeypatch.setattr(searching, "parse", watched)
    assert (await find(client, "insulatd mug"))["corrections"] and threads[0] is not threading.main_thread()


async def test_a_search_with_only_filters_lists_the_best_rated(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await upload(client, "id,title,color,rating,price\n1,Mug,red,4,5\n2,Cup,red,,5\n3,Jug,red,5,50\n4,Pot,blue,5,5\n")
    await world.work()
    found = await find(client, "red")
    assert ids(found) == ["3", "1", "2"] and found["meaning"] == "not_needed"
    assert ids(await find(client, "red under 10")) == ["1", "2"]
    nothing_red = await find(client, "red under 1")
    assert nothing_red["total"] == 0 and nothing_red["relaxed"] == ["color"]


async def test_a_colour_also_finds_its_shades(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await upload(client, "id,title,color\n1,Mug,Blue\n2,Mug,Navy Blue\n3,Mug,blue/white\n4,Mug,Bluebell\n5,Mug,red\n")
    await world.work()
    assert set(ids(await find(client, "blue mug"))) == {"1", "2", "3"}


async def test_a_new_file_keeps_labels_and_embeddings_of_unchanged_products(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await upload(client, "id,title,price\n1,Steel mug,5\n2,Glass cup,6\n")
    await world.work()
    label = {"query": "Mug", "product_id": "1", "grade": 2}
    assert (await client.put(f"{BASE}/labels", json=label)).status_code == 204
    await upload(client, "id,title,price\n1,Steel mug,9\n3,Clay jug,6\n")
    assert (await upload(client, "id,title\n1,a\n")).status_code == 409
    assert await world.worker.run_one()
    state = (await client.get(f"{BASE}/catalog")).json()
    assert (state["products"], state["embedded"], state["embedding"]) == (2, 1, True)
    await world.work()
    found = await find(client, "mug")
    assert found["results"][0]["product"]["price"] == "9" and found["labels"] == {"1": 2}
    assert (await find(client, "glass cup"))["total"] == 0
    assert (await client.post(f"{BASE}/catalog/embeddings")).status_code == 409
    assert (await client.delete(f"{BASE}/catalog")).status_code == 204
    assert (await client.get(f"{BASE}/catalog")).json()["products"] == 0
    assert (await client.get(f"{BASE}/search?q=mug")).status_code == 409


async def test_a_bad_file_keeps_the_old_catalog(world: World) -> None:
    client = await shop(world)
    assert (await upload(client, b"\xff\xfe\x00")).status_code == 422
    assert (await upload(client, "")).status_code == 422
    assert (await upload(client, "a,b\n1,2")).status_code == 202
    await world.work()
    state = (await client.get(f"{BASE}/catalog")).json()
    assert "id, title" in state["import_error"] and state["products"] == 64 and not state["importing"]
    rows = "\n".join(f"{i},Product {i}" for i in range(501))
    await upload(client, f"id,title\n{rows}")
    await world.work()
    assert "500 products" in (await client.get(f"{BASE}/catalog")).json()["import_error"]


async def test_only_one_of_two_uploads_at_once_is_accepted(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    answers = await asyncio.gather(*(upload(client, f"id,title\n{i},Mug\n") for i in range(4)))
    assert sorted(r.status_code for r in answers) == [202, 409, 409, 409]


async def test_claude_reads_a_search_and_is_checked(world: World) -> None:
    client = await shop(world)
    q = "algo rojo por menos de 30"
    assert (await client.get(f"{BASE}/search", params={"q": q, "ai": True})).status_code == 409
    world.model.answers = [READING]
    reading = (await client.post(f"{BASE}/readings", json={"query": q})).json()
    assert reading["status"] == "working"
    await world.work()
    reading = (await client.get(f"{BASE}/readings/{reading['id']}")).json()
    assert reading["status"] == "ready" and reading["dropped"] == ["brand Nike is not in the catalog"]
    found = await find(client, q, ai=True)
    assert found["filters"]["color"] == ["red"] and found["filters"]["price_max"] == "30" and found["dropped"]
    again = await client.post(f"{BASE}/readings", json={"query": q.upper()})
    assert again.json()["status"] == "ready" and len(world.model.prompts) == 1


async def test_without_ai_search_works_and_the_reason_is_shown(world: World) -> None:
    client = await shop(world)
    reading = (await client.post(f"{BASE}/readings", json={"query": "mug"})).json()
    await world.work()
    url = f"{BASE}/readings/{reading['id']}"
    assert "not switched on" in (await client.get(url)).json()["error"]
    assert (await find(client, "mug"))["results"]
    world.model.answers = [Unavailable("The AI service is busy.")]
    await client.post(f"{BASE}/readings", json={"query": "mug"})
    await world.work()
    assert (await client.get(url)).json()["error"] == "The AI service is busy."


async def test_quality_report_shows_that_the_rules_help(world: World) -> None:
    client = await shop(world)
    answers = await asyncio.gather(*(client.post(f"{BASE}/quality/report") for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [202, 409, 409]
    await world.work()
    report = (await client.get(f"{BASE}/quality")).json()["report"]
    assert report["status"] == "ready" and report["queries"] == 24
    assert report["summary"]["rules"]["ndcg"] > 0.9 > report["summary"]["keyword"]["ndcg"]
    assert "hybrid" in report["summary"]


async def test_labels_are_limited_and_removable(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    await upload(client, "id,title\n1,Mug\n")
    await world.work()
    monkeypatch.setattr(quality, "MAX_LABELLED_SEARCHES", 1)

    async def label(query: str, grade: int | None, product: str = "1") -> int:
        body = {"query": query, "product_id": product, "grade": grade}
        return (await client.put(f"{BASE}/labels", json=body)).status_code

    assert [await label("mug", 2), await label("mug", 0), await label("cup", 1)] == [204, 204, 402]
    assert [await label("mug", None), await label("cup", 1), await label("cup", 1, "nope")] == [204, 204, 404]


async def test_hostile_input(world: World) -> None:
    client = await shop(world)
    for q in ("", "a\x00b", "x" * 201):
        assert (await client.get(f"{BASE}/search", params={"q": q})).status_code == 422
    for q in ("%_'\\", "((((", "-" * 200, "zzzzzzzz " * 22, "😀"):
        await find(client, q)
    assert (await client.get(f"{BASE}/search?q=mug&ignore=nope")).status_code == 422
    assert (await upload(client, "id,title\n1," + "x" * 300)).status_code == 202


async def test_a_failing_import_ends_with_a_message(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setattr(catalog, "build_index", lambda _: 1 / 0)
    await upload(client, "id,title\n1,Mug\n")
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    state = (await client.get(f"{BASE}/catalog")).json()
    assert "app failed" in state["import_error"] and not state["importing"]


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await shop(world, "ann@example.com"), await world.sign_up("bob@example.com", "Bob")
    await upload(bob, "id,title\nB1,Copper kettle\n")
    reading = (await ann.post(f"{BASE}/readings", json={"query": "mug"})).json()["id"]
    await world.work()
    assert (await bob.get(f"{BASE}/readings/{reading}")).status_code == 404
    label = {"query": "mug", "product_id": "P01", "grade": 2}
    assert (await bob.put(f"{BASE}/labels", json=label)).status_code == 404
    assert (await find(bob, "insulated mug"))["results"] == [] and ids(await find(bob, "kettle")) == ["B1"]
    assert (await bob.get(f"{BASE}/quality")).json()["labelled_searches"] == 0
    assert (await bob.delete(f"{BASE}/catalog")).status_code == 204
    assert (await ann.get(f"{BASE}/catalog")).json()["products"] == 64


async def test_the_database_itself_separates_customers(world: World) -> None:
    client = await shop(world)
    await find(client, "mug")
    await client.post(f"{BASE}/readings", json={"query": "mug"})
    await client.post(f"{BASE}/quality/report")
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]

    async def rows(org_id: Any, table: str) -> int:
        async with world.services.database.transaction(org_id) as db:
            return (await (await db.execute(f"SELECT count(*) AS n FROM catalog_search_{table}")).fetchone())["n"]

    assert all([await rows(org, table) > 0 for table in TABLES])
    assert [await rows(None, table) for table in TABLES] == [0] * len(TABLES)
