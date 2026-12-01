import asyncio
import json

from lighter_fake import utc
from ws_fakes import Clock, CountingPool, FakeConnect, FakeSocket, make_ws, open_pool, stats_message

from desk.data.quality import FeedStatus


async def test_a_burst_of_messages_writes_feed_status_once_per_symbol_per_interval(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    counting = CountingPool(pool)
    clock = Clock(utc(2026, 12, 1, 12))
    status = FeedStatus(counting, "mainnet", 5, clock)
    burst = [stats_message(1 + i % 2) for i in range(1000)]
    done = asyncio.Event()
    handled = 0

    async def on_stats(symbol: str, stats: dict, server_ts, recv) -> None:
        nonlocal handled
        handled += 1
        if handled == len(burst):
            done.set()

    ws = make_ws(FakeConnect([FakeSocket(burst)]), status, on_stats)
    task = asyncio.create_task(ws.run())
    await asyncio.wait_for(done.wait(), 10)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert counting.writes == 2

    clock.advance(4.9)
    await status.seen("market_stats", "BTC")
    assert counting.writes == 2
    clock.advance(0.2)
    await status.seen("market_stats", "BTC")
    assert counting.writes == 3
    await status.seen("market_stats", "ETH")
    assert counting.writes == 4
    await pool.close()


async def test_noise_is_ignored_and_the_ping_goes_out_on_schedule(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    socket = FakeSocket(
        [
            json.dumps({"type": "connected", "session_id": "x"}),
            json.dumps({"type": "pong"}),
            "not json at all",
            stats_message(market_id=99),
            json.dumps({"type": "update/trade", "trades": []}),
            stats_message(market_id=1),
        ]
    )
    seen: list[str] = []
    got = asyncio.Event()
    sleeps: list[float] = []

    async def on_stats(symbol: str, stats: dict, server_ts, recv) -> None:
        seen.append(symbol)
        got.set()

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await asyncio.sleep(0.01)

    ws = make_ws(FakeConnect([socket]), FeedStatus(pool, "mainnet", 5), on_stats, sleep=sleep)
    task = asyncio.create_task(ws.run())
    await asyncio.wait_for(got.wait(), 5)
    await asyncio.sleep(0.1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert seen == ["BTC"]
    assert json.dumps({"type": "ping"}) in socket.sent
    assert set(sleeps) == {50}
    await pool.close()
