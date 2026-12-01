import json
from datetime import timedelta

from lighter_fake import utc
from psycopg import AsyncConnection

BASE = utc(2026, 11, 20, 0)
AS_OF = utc(2026, 11, 20, 12)


async def seed_market(conn: AsyncConnection, *, network: str = "mainnet") -> None:
    candles = [
        (network, "BTC", "15m", BASE + timedelta(minutes=15 * k), BASE + timedelta(minutes=15 * (k + 1)))
        for k in range(96)
    ]
    await _many(
        conn,
        "insert into market.candles (source_network, symbol, interval, open_time, close_time, "
        "open, high, low, close, volume_base, volume_quote) "
        "values (%s, %s, %s, %s, %s, 100, 110, 90, 105, 1, 100)",
        candles,
    )
    hourly = [(network, "BTC", BASE + timedelta(hours=h)) for h in range(36)]
    await _many(
        conn,
        "insert into market.funding (source_network, symbol, time, rate_per_hour) "
        "values (%s, %s, %s, 0.00001)",
        hourly,
    )
    await _many(
        conn,
        "insert into market.oi_hourly (source_network, symbol, hour, oi_base, oi_usd, mark) "
        "values (%s, %s, %s, 10, 1000, 100)",
        hourly,
    )
    minutes = [(network, "BTC", BASE + timedelta(minutes=m)) for m in range(0, 36 * 60, 5)]
    await _many(
        conn,
        "insert into market.market_ctx (source_network, symbol, ts, mark, index_price, funding_rate, oi_usd, "
        "oi_base, recv_ts) values (%s, %s, %s, 100, 100, 0.00001, 1000, 10, now())",
        minutes,
    )
    await _many(
        conn,
        "insert into market.book_top (source_network, symbol, ts, best_bid, best_ask, bids, asks) "
        "values (%s, %s, %s, 99, 101, '[]', '[]')",
        [(network, "BTC", BASE + timedelta(minutes=m)) for m in range(0, 36 * 60, 60)],
    )


async def seed_news_and_sentiment(conn: AsyncConnection) -> None:
    await _many(
        conn,
        "insert into market.news (source, url, title, published_at, fetched_at, content_hash) "
        "values ('coindesk', %s, %s, %s, %s, 'h')",
        [
            ("u/early", "early", AS_OF - timedelta(hours=3), AS_OF - timedelta(hours=2)),
            ("u/late-fetch", "late fetch", AS_OF - timedelta(hours=3), AS_OF + timedelta(hours=1)),
            ("u/future", "future", AS_OF + timedelta(hours=1), AS_OF + timedelta(hours=1)),
        ],
    )
    await _many(
        conn,
        "insert into market.sentiment (source, ts, value, label) values ('fear_greed', %s, %s, 'Fear')",
        [(BASE - timedelta(days=1), 20), (BASE, 25), (BASE + timedelta(days=1), 30)],
    )


async def make_run(conn: AsyncConnection, as_of=AS_OF) -> str:
    row = await (
        await conn.execute(
            "insert into desk.runs (network, kind, symbol, as_of, model_profile, created_by) "
            "values ('paper', 'historical', 'BTC', %s, 'free', 'test') returning id",
            (as_of,),
        )
    ).fetchone()
    return str(row["id"])


async def _many(conn: AsyncConnection, query: str, rows: list[tuple]) -> None:
    async with conn.cursor() as cur:
        await cur.executemany(query, rows)


def dumps(value: object) -> str:
    return json.dumps(value, default=str)
