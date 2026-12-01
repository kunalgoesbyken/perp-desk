from decimal import Decimal

import httpx
import psycopg
from lighter_fake import fixture, utc

from desk.data.news import sync_fear_greed


def client(body: dict) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)))


async def test_full_history_loads_once_and_a_new_day_adds_one_row(own_db: psycopg.AsyncConnection) -> None:
    body = fixture("news/fear_greed.json")
    assert await sync_fear_greed(own_db, client(body), "https://fng.test") == 5
    assert await sync_fear_greed(own_db, client(body), "https://fng.test") == 0
    newest = int(body["data"][0]["timestamp"])
    body["data"].insert(0, {"value": "40", "value_classification": "Fear", "timestamp": str(newest + 86400)})
    assert await sync_fear_greed(own_db, client(body), "https://fng.test") == 1
    rows = await (await own_db.execute("select * from market.sentiment order by ts desc limit 2")).fetchall()
    assert [(r["source"], r["value"], r["label"]) for r in rows][0] == ("fear_greed", Decimal(40), "Fear")
    assert rows[0]["ts"] - rows[1]["ts"] == utc(2026, 12, 2) - utc(2026, 12, 1)


async def test_a_revised_value_for_an_existing_day_overwrites_it(own_db: psycopg.AsyncConnection) -> None:
    body = fixture("news/fear_greed.json")
    await sync_fear_greed(own_db, client(body), "https://fng.test")
    body["data"][0]["value"] = "99"
    assert await sync_fear_greed(own_db, client(body), "https://fng.test") == 1
    row = await (
        await own_db.execute("select value from market.sentiment order by ts desc limit 1")
    ).fetchone()
    assert row["value"] == Decimal(99)
