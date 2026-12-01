import psycopg
from lighter_fake import FakeLighter, hours, series_counts, utc

from desk.data.backfill import backfill

UNTIL = utc(2026, 11, 20, 12)
SYMBOLS = ["BTC", "ETH"]


async def test_second_run_inserts_nothing_and_counts_do_not_change(own_db: psycopg.AsyncConnection) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    first = await backfill(own_db, fake.rest(), SYMBOLS, ["15m", "1h"], 7, UNTIL)
    counts = await series_counts(own_db)
    fake.calls.clear()
    second = await backfill(own_db, fake.rest(), SYMBOLS, ["15m", "1h"], 7, UNTIL)
    assert counts == {
        "candles_15m:BTC": 672,
        "candles_15m:ETH": 672,
        "candles_1h:BTC": 168,
        "candles_1h:ETH": 168,
        "funding:BTC": 169,
        "funding:ETH": 169,
    }
    assert await series_counts(own_db) == counts
    assert sum(second.inserted.values()) == 0
    assert sum(first.inserted.values()) == sum(counts.values())
    assert first.gaps == [] and second.gaps == []


async def test_a_finished_window_costs_no_candle_or_funding_requests_on_rerun(
    own_db: psycopg.AsyncConnection,
) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    await backfill(own_db, fake.rest(), SYMBOLS, ["15m", "1h"], 7, UNTIL)
    fake.calls.clear()
    await backfill(own_db, fake.rest(), SYMBOLS, ["15m", "1h"], 7, UNTIL)
    assert fake.calls == []
