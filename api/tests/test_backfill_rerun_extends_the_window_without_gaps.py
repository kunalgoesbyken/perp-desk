import psycopg
from lighter_fake import FakeLighter, hours, series_counts, utc

from desk.data.backfill import backfill

UNTIL = utc(2026, 11, 20, 12)


async def gap_count(conn: psycopg.AsyncConnection) -> int:
    return (await (await conn.execute("select count(*) as n from market.data_gaps")).fetchone())["n"]


async def test_later_until_fills_the_tail_between_the_old_and_new_until(
    own_db: psycopg.AsyncConnection,
) -> None:
    fake = FakeLighter(now=UNTIL + hours(5))
    await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 2, UNTIL)
    before = (await series_counts(own_db))["candles_15m:BTC"]
    await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 2, UNTIL + hours(3))
    counts = await series_counts(own_db)
    assert before == 192
    assert counts["candles_15m:BTC"] == 192 + 12
    assert await gap_count(own_db) == 0


async def test_more_days_continue_backward_from_the_stored_cursor(own_db: psycopg.AsyncConnection) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 2, UNTIL)
    fake.calls.clear()
    await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 7, UNTIL)
    assert (await series_counts(own_db))["candles_15m:BTC"] == 672
    assert await gap_count(own_db) == 0
    oldest_request = min(int(p["start_timestamp"]) for path, p in fake.calls if path == "/api/v1/candles")
    assert oldest_request == round((UNTIL.timestamp() - 7 * 86400) * 1000)
