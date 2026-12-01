import asyncio
import json
from datetime import UTC, datetime

import httpx
from lighter_fake import FIXTURES, FakeLighter
from ws_fakes import FakeConnect, FakeSocket, dropped, open_pool, stats_message

from desk.data.quality import FeedStatus
from desk.data.recorder import Recorder, record_book_top, refresh_candles


def feeds_client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "alternative.me" in host:
            return httpx.Response(200, content=(FIXTURES / "news" / "fear_greed.json").read_bytes())
        name = "coindesk" if "coindesk" in host else "cointelegraph"
        return httpx.Response(200, content=(FIXTURES / "news" / f"{name}.xml").read_bytes())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def scalar(pool, query: str) -> int:
    async with pool.connection() as conn:
        return (await (await conn.execute(query)).fetchone())["n"]


async def wait_for_rows(pool, connect: FakeConnect) -> None:
    news = "select count(*) as n from market.news"
    ctx = "select count(distinct symbol) as n from market.market_ctx"
    book = "select count(*) as n from market.book_top"
    for _ in range(300):
        counts = [await scalar(pool, q) for q in (news, ctx, book)]
        if connect.opened >= 2 and counts == [6, 3, 3]:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("recorder did not write every feed in time")


async def test_recorder_writes_ctx_book_candles_news_and_feed_status_then_stops(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    fake = FakeLighter(now=datetime.now(UTC))
    first = FakeSocket([stats_message(1), stats_message(0), stats_message(2), dropped()])
    second = FakeSocket([stats_message(1)])
    connect = FakeConnect([first, second])
    recorder = Recorder(
        pool, {"mainnet": fake.rest()}, ["BTC", "ETH", "SOL"], http=feeds_client(), connect=connect
    )
    task = asyncio.create_task(recorder.run())
    async with asyncio.timeout(15):
        await wait_for_rows(pool, connect)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert await scalar(pool, "select count(distinct symbol) as n from market.market_ctx") == 3
    assert await scalar(pool, "select count(*) as n from market.book_top") == 3
    assert await scalar(pool, "select count(*) as n from market.sentiment") == 5
    assert await scalar(pool, "select count(*) as n from market.candles where interval = '1m'") > 0
    async with pool.connection() as conn:
        channels = {
            r["channel"]
            for r in await (await conn.execute("select channel from market.feed_status")).fetchall()
        }
    assert {"market_stats", "book_top", "candles_1m", "news"} <= channels
    subscribes = [json.loads(m)["channel"] for m in second.sent if json.loads(m)["type"] == "subscribe"]
    assert sorted(subscribes) == ["market_stats/0", "market_stats/1", "market_stats/2"]
    await pool.close()


async def test_book_top_stores_at_most_the_configured_levels_per_side(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    fake = FakeLighter(now=datetime.now(UTC))

    stored = await record_book_top(
        pool, fake.rest(), "mainnet", ["BTC", "ETH"], FeedStatus(pool, "mainnet", 5)
    )
    assert stored == 2
    async with pool.connection() as conn:
        rows = await (await conn.execute("select * from market.book_top")).fetchall()
    assert len(rows) == 2
    for row in rows:
        assert 0 < len(row["bids"]) <= 10 and 0 < len(row["asks"]) <= 10
        assert row["best_bid"] < row["best_ask"]
    await pool.close()


async def test_candle_refresh_seeds_recent_one_minute_candles_and_never_duplicates(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    now = datetime(2026, 12, 1, 12, 7, 30, tzinfo=UTC)
    fake = FakeLighter(now=now)
    await refresh_candles(pool, fake.rest(), "mainnet", ["BTC"], now)
    first = await scalar(pool, "select count(*) as n from market.candles where interval = '1m'")
    await refresh_candles(pool, fake.rest(), "mainnet", ["BTC"], now)
    assert first == 9
    assert await scalar(pool, "select count(*) as n from market.candles where interval = '1m'") == first
    later = datetime(2026, 12, 1, 12, 12, 30, tzinfo=UTC)
    fake.now = later
    await refresh_candles(pool, fake.rest(), "mainnet", ["BTC"], later)
    assert await scalar(pool, "select count(*) as n from market.candles where interval = '1m'") == 14
    assert await scalar(pool, "select count(*) as n from market.data_gaps") == 0
    await pool.close()
