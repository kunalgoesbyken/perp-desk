import psycopg
from lighter_fake import FakeLighter, hours, utc

from desk.data.backfill import backfill

UNTIL = utc(2026, 11, 20, 12)


async def test_candles_still_forming_at_until_are_never_stored(own_db: psycopg.AsyncConnection) -> None:
    fake = FakeLighter(now=UNTIL + hours(1))
    await backfill(own_db, fake.rest(), ["BTC"], ["15m", "1h"], 2, UNTIL)
    rows = await (
        await own_db.execute(
            "select interval, max(open_time) as last_open, max(close_time) as last_close "
            "from market.candles group by interval order by interval"
        )
    ).fetchall()
    assert {r["interval"]: (r["last_open"], r["last_close"]) for r in rows} == {
        "15m": (utc(2026, 11, 20, 11, 45), UNTIL),
        "1h": (utc(2026, 11, 20, 11), UNTIL),
    }
    funding = await (await own_db.execute("select max(time) as t from market.funding")).fetchone()
    assert funding["t"] == UNTIL
