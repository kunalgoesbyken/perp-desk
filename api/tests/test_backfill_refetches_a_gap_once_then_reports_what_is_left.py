import psycopg
from lighter_fake import FakeLighter, hours, utc

from desk.data.backfill import backfill

UNTIL = utc(2026, 11, 20, 12)
HOLE = utc(2026, 11, 19, 6, 30)


def ms(value) -> int:
    return round(value.timestamp() * 1000)


async def test_a_gap_the_venue_fills_on_the_second_try_is_closed(own_db: psycopg.AsyncConnection) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    fake.hidden_once.add(("15m", ms(HOLE)))
    result = await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 2, UNTIL)
    assert result.gaps == []
    row = await (
        await own_db.execute("select count(*) as n from market.candles where open_time = %s", (HOLE,))
    ).fetchone()
    assert row["n"] == 1


async def test_a_gap_the_venue_never_fills_is_refetched_once_and_reported(
    own_db: psycopg.AsyncConnection,
) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    fake.hidden.add(("15m", ms(HOLE)))
    result = await backfill(own_db, fake.rest(), ["BTC"], ["15m"], 2, UNTIL)
    assert [(g["dataset"], g["symbol"], g["gap_start"], g["gap_end"]) for g in result.gaps] == [
        ("candles_15m", "BTC", HOLE, utc(2026, 11, 19, 6, 45))
    ]
    refetches = [
        p for path, p in fake.calls if path == "/api/v1/candles" and int(p["start_timestamp"]) == ms(HOLE)
    ]
    assert len(refetches) == 1
