from datetime import datetime, timedelta

import psycopg
import pytest
from data_seed import AS_OF, BASE, make_run, seed_market

from desk.data.asof import DataView


async def test_candle_closing_exactly_at_as_of_is_included_and_one_microsecond_earlier_is_not(
    db: psycopg.AsyncConnection,
) -> None:
    await seed_market(db)
    exact = await DataView(db, AS_OF).candles("BTC", "15m", 1)
    earlier = await DataView(db, AS_OF - timedelta(microseconds=1)).candles("BTC", "15m", 1)
    assert exact[0].close_time == AS_OF
    assert earlier[0].close_time == AS_OF - timedelta(minutes=15)


async def test_limit_larger_than_available_returns_what_exists(db: psycopg.AsyncConnection) -> None:
    await seed_market(db)
    rows = await DataView(db, BASE + timedelta(minutes=45)).candles("BTC", "15m", 500)
    assert [r.open_time for r in rows] == [BASE, BASE + timedelta(minutes=15), BASE + timedelta(minutes=30)]


async def test_missing_latest_rows_come_back_as_none(db: psycopg.AsyncConnection) -> None:
    await seed_market(db)
    view = DataView(db, BASE - timedelta(days=1))
    assert await view.market_ctx_latest("BTC") is None
    assert await view.book_top_latest("BTC") is None
    assert await view.sentiment_latest() == []


async def test_other_source_network_rows_are_never_returned(db: psycopg.AsyncConnection) -> None:
    await seed_market(db, network="testnet")
    assert await DataView(db, AS_OF).candles("BTC", "15m", 10) == []
    assert len(await DataView(db, AS_OF, source_network="testnet").candles("BTC", "15m", 10)) == 10


async def test_naive_as_of_is_rejected(db: psycopg.AsyncConnection) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        DataView(db, datetime(2026, 11, 20, 12))


async def test_without_a_run_nothing_is_logged(db: psycopg.AsyncConnection) -> None:
    await seed_market(db)
    run_id = await make_run(db)
    await DataView(db, AS_OF).candles("BTC", "15m", 5)
    row = await (
        await db.execute("select count(*) as n from desk.run_reads where run_id = %s", (run_id,))
    ).fetchone()
    assert row["n"] == 0


async def test_returned_rows_are_frozen(db: psycopg.AsyncConnection) -> None:
    await seed_market(db)
    candle = (await DataView(db, AS_OF).candles("BTC", "15m", 1))[0]
    with pytest.raises(Exception, match="frozen"):
        candle.close = 1
