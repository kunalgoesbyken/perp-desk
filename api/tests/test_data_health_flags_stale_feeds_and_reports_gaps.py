from datetime import timedelta

import psycopg
from lighter_fake import utc

from desk.data.quality import health

NOW = utc(2026, 11, 20, 12)


async def feed(db: psycopg.AsyncConnection, channel: str, symbol: str, last_msg_at) -> None:
    await db.execute(
        "insert into market.feed_status (source_network, channel, symbol, last_msg_at) "
        "values ('mainnet', %s, %s, %s)",
        (channel, symbol, last_msg_at),
    )


async def test_feed_is_stale_only_when_older_than_its_channel_limit(db: psycopg.AsyncConnection) -> None:
    await feed(db, "market_stats", "BTC", NOW - timedelta(seconds=30))
    await feed(db, "market_stats", "ETH", NOW - timedelta(seconds=31))
    await feed(db, "book_top", "BTC", NOW - timedelta(seconds=31))
    await feed(db, "market_stats", "SOL", None)
    report = await health(db, NOW)
    stale = {(f.channel, f.symbol): f.stale for f in report.feeds}
    assert stale == {
        ("market_stats", "BTC"): False,
        ("market_stats", "ETH"): True,
        ("book_top", "BTC"): False,
        ("market_stats", "SOL"): True,
    }
    sol = next(f for f in report.feeds if f.symbol == "SOL")
    assert sol.age_s is None


async def test_gaps_in_the_window_and_the_database_size_are_reported(db: psycopg.AsyncConnection) -> None:
    for hour in (0, 1, 3):
        await db.execute(
            "insert into market.candles (source_network, symbol, interval, open_time, close_time, "
            "open, high, low, close, volume_base) values ('mainnet', 'BTC', '1h', %s, %s, 1, 1, 1, 1, 1)",
            (NOW - timedelta(hours=10 - hour), NOW - timedelta(hours=9 - hour)),
        )
    report = await health(db, NOW)
    assert [(g.dataset, g.symbol, g.gap_start) for g in report.gaps] == [
        ("candles_1h", "BTC", NOW - timedelta(hours=8))
    ]
    assert report.db_size_mb > 0
    assert report.db_size_alert is False


async def test_gaps_older_than_the_backfill_window_are_ignored(db: psycopg.AsyncConnection) -> None:
    old = NOW - timedelta(days=90)
    for hour in (0, 5):
        await db.execute(
            "insert into market.funding (source_network, symbol, time, rate_per_hour) "
            "values ('mainnet', 'BTC', %s, 0)",
            (old + timedelta(hours=hour),),
        )
    assert (await health(db, NOW)).gaps == []
