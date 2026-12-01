import psycopg
import pytest
from lighter_fake import FakeLighter, Killed, hours, series_counts, utc

from desk.data.backfill import backfill
from desk.db import connect
from desk.migrate import migrate

UNTIL = utc(2026, 11, 20, 12)
SYMBOLS = ["BTC", "ETH"]
INTERVALS = ["15m", "1h"]


async def test_rerun_after_a_kill_matches_an_uninterrupted_run(
    own_db: psycopg.AsyncConnection, fresh_db_dsn: object
) -> None:
    clean_dsn = fresh_db_dsn()
    await migrate(clean_dsn)
    async with connect(clean_dsn) as clean:
        clean_fake = FakeLighter(now=UNTIL + hours(1))
        await backfill(clean, clean_fake.rest(), SYMBOLS, INTERVALS, 7, UNTIL)
        expected = await series_counts(clean)
        full_calls = clean_fake.candle_calls()

    fake = FakeLighter(now=UNTIL + hours(1))
    fake.kill_after_candle_calls = 3
    with pytest.raises(Killed):
        await backfill(own_db, fake.rest(), SYMBOLS, INTERVALS, 7, UNTIL)
    await own_db.rollback()
    partial = await series_counts(own_db)
    assert 0 < sum(partial.values()) < sum(expected.values())
    progress = await (await own_db.execute("select count(*) as n from market.backfill_progress")).fetchone()
    assert progress["n"] >= 1

    fake.kill_after_candle_calls = None
    fake.calls.clear()
    result = await backfill(own_db, fake.rest(), SYMBOLS, INTERVALS, 7, UNTIL)

    assert await series_counts(own_db) == expected
    assert result.gaps == []
    gaps = await (await own_db.execute("select count(*) as n from market.data_gaps")).fetchone()
    assert gaps["n"] == 0
    assert fake.candle_calls() < full_calls
