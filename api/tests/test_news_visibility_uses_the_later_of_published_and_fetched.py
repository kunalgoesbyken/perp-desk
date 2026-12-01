from datetime import timedelta

import psycopg
from data_seed import AS_OF

from desk.data.asof import DataView


async def insert(db: psycopg.AsyncConnection, url: str, published, fetched) -> None:
    await db.execute(
        "insert into market.news (source, url, title, published_at, fetched_at, content_hash) "
        "values ('x', %s, %s, %s, %s, 'h')",
        (url, url, published, fetched),
    )


async def test_item_published_early_but_fetched_after_as_of_is_hidden(db: psycopg.AsyncConnection) -> None:
    await insert(db, "a", AS_OF - timedelta(hours=5), AS_OF + timedelta(seconds=1))
    await insert(db, "b", AS_OF - timedelta(hours=5), AS_OF)
    assert [n.url for n in await DataView(db, AS_OF).news(10)] == ["b"]


async def test_item_without_a_published_time_is_visible_only_after_it_was_fetched(
    db: psycopg.AsyncConnection,
) -> None:
    await insert(db, "c", None, AS_OF - timedelta(minutes=1))
    await insert(db, "d", None, AS_OF + timedelta(minutes=1))
    assert [n.url for n in await DataView(db, AS_OF).news(10)] == ["c"]


async def test_since_and_limit_apply_to_the_visible_time_newest_first(db: psycopg.AsyncConnection) -> None:
    for i in range(5):
        await insert(db, f"n{i}", AS_OF - timedelta(hours=i), AS_OF - timedelta(hours=i))
    view = DataView(db, AS_OF)
    assert [n.url for n in await view.news(2)] == ["n0", "n1"]
    assert [n.url for n in await view.news(10, AS_OF - timedelta(hours=2))] == ["n0", "n1", "n2"]
