from datetime import timedelta

import httpx
import psycopg
from lighter_fake import FIXTURES, utc

from desk.data.news import poll_feeds

FEEDS = {"coindesk": "https://feeds.test/coindesk", "cointelegraph": "https://feeds.test/cointelegraph"}
NOW = utc(2026, 12, 1, 14)


def feed_client(replace: tuple[str, str] | None = None) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        text = (FIXTURES / "news" / f"{name}.xml").read_text(encoding="utf-8")
        if replace and name == "coindesk":
            text = text.replace(*replace)
        return httpx.Response(200, content=text.encode("utf-8"))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def rows(conn: psycopg.AsyncConnection) -> list[dict]:
    cursor = await conn.execute("select * from market.news order by url")
    return await cursor.fetchall()


async def test_polling_the_same_feeds_twice_stores_each_url_once(own_db: psycopg.AsyncConnection) -> None:
    first = await poll_feeds(own_db, feed_client(), FEEDS, NOW)
    stored = await rows(own_db)
    second = await poll_feeds(own_db, feed_client(), FEEDS, NOW + timedelta(minutes=5))
    assert first == {"coindesk": 3, "cointelegraph": 3}
    assert second == {"coindesk": 0, "cointelegraph": 0}
    assert await rows(own_db) == stored
    assert len(stored) == 6


async def test_changed_content_updates_the_row_and_moves_fetched_at(own_db: psycopg.AsyncConnection) -> None:
    await poll_feeds(own_db, feed_client(), FEEDS, NOW)
    before = {r["url"]: r for r in await rows(own_db)}
    changed_title = next(r["title"] for r in before.values() if r["source"] == "coindesk")
    later = NOW + timedelta(hours=1)
    result = await poll_feeds(own_db, feed_client((changed_title, "a corrected headline")), FEEDS, later)
    after = {r["url"]: r for r in await rows(own_db)}
    changed = [u for u in after if after[u] != before[u]]
    assert result["coindesk"] == 1 and len(after) == 6 and len(changed) == 1
    row = after[changed[0]]
    assert row["title"] == "a corrected headline"
    assert row["content_hash"] != before[changed[0]]["content_hash"]
    assert row["fetched_at"] == later
    assert row["id"] == before[changed[0]]["id"]


async def test_tracking_params_and_html_are_stripped_before_storing(own_db: psycopg.AsyncConnection) -> None:
    await poll_feeds(own_db, feed_client(), FEEDS, NOW)
    for row in await rows(own_db):
        assert "utm_" not in row["url"]
        assert "<" not in (row["summary"] or "")
    telegraph = [r for r in await rows(own_db) if r["source"] == "cointelegraph"]
    assert all(r["url"].startswith("https://cointelegraph.com/") for r in telegraph)


async def test_published_time_is_kept_and_fetched_time_is_the_poll_time(
    own_db: psycopg.AsyncConnection,
) -> None:
    await poll_feeds(own_db, feed_client(), FEEDS, NOW)
    for row in await rows(own_db):
        assert row["published_at"] is not None and row["published_at"] <= NOW
        assert row["fetched_at"] == NOW
