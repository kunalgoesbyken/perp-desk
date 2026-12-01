from datetime import timedelta

import psycopg
from lighter_fake import FakeLighter, hours, series_counts, utc

from desk.data.backfill import backfill, heal_since_last, store_candles

UNTIL = utc(2026, 11, 20, 12)


async def test_heal_after_a_long_sleep_pages_through_more_than_one_call(
    own_db: psycopg.AsyncConnection,
) -> None:
    fake = FakeLighter(now=UNTIL)
    rest = fake.rest()
    seed = await rest.candles("BTC", "1m", UNTIL - hours(1), UNTIL - hours(1))
    await store_candles(own_db, "mainnet", seed)
    await own_db.commit()

    fake.now = UNTIL + hours(13)
    fake.calls.clear()
    healed = await heal_since_last(own_db, rest, ["BTC"], ["1m"], now=fake.now)

    expected = 13 * 60 + 60 - 1
    assert healed["candles_1m:BTC"] == expected
    assert (await series_counts(own_db))["candles_1m:BTC"] == expected + 1
    assert fake.candle_calls() == 2
    gaps = await (await own_db.execute("select count(*) as n from market.data_gaps")).fetchone()
    assert gaps["n"] == 0


async def test_heal_leaves_series_that_were_never_backfilled_alone(own_db: psycopg.AsyncConnection) -> None:
    fake = FakeLighter(now=UNTIL)
    healed = await heal_since_last(own_db, fake.rest(), ["BTC"], ["15m"], now=UNTIL)
    assert healed == {}
    assert fake.calls == []


async def test_heal_stores_only_candles_closed_at_now(own_db: psycopg.AsyncConnection) -> None:
    fake = FakeLighter(now=UNTIL)
    await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 1, UNTIL)
    now = UNTIL + hours(1) + timedelta(minutes=7)
    fake.now = now
    await heal_since_last(own_db, fake.rest(), ["BTC"], ["15m"], now=now)
    row = await (await own_db.execute("select max(close_time) as t from market.candles")).fetchone()
    assert row["t"] == UNTIL + hours(1)
