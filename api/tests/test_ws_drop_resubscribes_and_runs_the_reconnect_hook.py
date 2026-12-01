import asyncio
import json

from ws_fakes import FakeConnect, FakeSocket, dropped, instant_sleep, make_ws, open_pool, stats_message

from desk.data.quality import FeedStatus

CHANNELS = ["market_stats/0", "market_stats/1", "market_stats/2"]


def channels(socket: FakeSocket) -> list[str]:
    return [json.loads(m)["channel"] for m in socket.sent if json.loads(m)["type"] == "subscribe"]


async def test_drop_leads_to_backoff_resubscribe_and_exactly_one_reconnect_hook(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    first = FakeSocket([stats_message(1), dropped()])
    second = FakeSocket([stats_message(2)])
    seen: list[str] = []
    delays: list[float] = []
    hook_calls: list[int] = []
    hook_done = asyncio.Event()
    both_seen = asyncio.Event()

    async def on_stats(symbol: str, stats: dict, server_ts, recv) -> None:
        seen.append(symbol)
        if len(seen) == 2:
            both_seen.set()

    async def on_reconnect() -> None:
        hook_calls.append(len(seen))
        hook_done.set()

    async def sleep(seconds: float) -> None:
        delays.append(seconds)
        await instant_sleep(seconds)

    status = FeedStatus(pool, "mainnet", 5)
    ws = make_ws(FakeConnect([first, second]), status, on_stats, on_reconnect, sleep=sleep)
    task = asyncio.create_task(ws.run())
    await asyncio.wait_for(hook_done.wait(), 5)
    await asyncio.wait_for(both_seen.wait(), 5)
    ws.stop()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert channels(first) == CHANNELS and channels(second) == CHANNELS
    assert seen == ["BTC", "SOL"]
    assert hook_calls == [1]
    reconnect_delays = [d for d in delays if d != 50]
    assert len(reconnect_delays) == 1 and 1 <= reconnect_delays[0] <= 60

    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "select channel, symbol, last_msg_at, last_error from market.feed_status order by symbol"
            )
        ).fetchall()
    by_key = {(r["channel"], r["symbol"]): r for r in rows}
    assert by_key[("market_stats", "")]["last_error"].startswith("ConnectionClosedError")
    assert by_key[("market_stats", "BTC")]["last_msg_at"] is not None
    assert by_key[("market_stats", "SOL")]["last_msg_at"] is not None
    await pool.close()


async def test_the_reconnect_hook_does_not_run_on_the_first_connect(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    socket = FakeSocket([stats_message(1)])
    calls: list[str] = []
    got = asyncio.Event()

    async def on_stats(symbol: str, stats: dict, server_ts, recv) -> None:
        got.set()

    async def on_reconnect() -> None:
        calls.append("hook")

    ws = make_ws(FakeConnect([socket]), FeedStatus(pool, "mainnet", 5), on_stats, on_reconnect)
    task = asyncio.create_task(ws.run())
    await asyncio.wait_for(got.wait(), 5)
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert calls == []
    await pool.close()


async def test_a_failing_reconnect_hook_does_not_stop_the_feed(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    sockets = [FakeSocket([dropped()]), FakeSocket([stats_message(0)])]
    seen: list[str] = []
    got = asyncio.Event()

    async def on_stats(symbol: str, stats: dict, server_ts, recv) -> None:
        seen.append(symbol)
        got.set()

    async def on_reconnect() -> None:
        raise RuntimeError("heal failed")

    ws = make_ws(FakeConnect(sockets), FeedStatus(pool, "mainnet", 5), on_stats, on_reconnect)
    task = asyncio.create_task(ws.run())
    await asyncio.wait_for(got.wait(), 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert seen == ["ETH"]
    await pool.close()


def test_backoff_stays_within_bounds_and_grows_to_the_cap() -> None:
    ws = make_ws(FakeConnect([]), None, None, jitter=lambda low, high: high)
    assert [ws.backoff_delay(a) for a in range(9)] == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    floor = make_ws(FakeConnect([]), None, None, jitter=lambda low, high: low)
    assert {floor.backoff_delay(a) for a in range(9)} == {1}
