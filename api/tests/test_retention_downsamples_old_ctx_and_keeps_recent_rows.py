from datetime import timedelta

import psycopg
from lighter_fake import utc

from desk.data.retention import run_retention

NOW = utc(2026, 11, 20, 12)
OLD = NOW - timedelta(days=5)
CUTOFF = NOW - timedelta(days=3)


async def ctx_rows(
    db: psycopg.AsyncConnection, network: str, symbol: str, start, count: int, step_s: int
) -> None:
    async with db.cursor() as cur:
        await cur.executemany(
            "insert into market.market_ctx (source_network, symbol, ts, mark, recv_ts) "
            "values (%s, %s, %s, 1, %s)",
            [
                (
                    network,
                    symbol,
                    start + timedelta(seconds=step_s * i),
                    start + timedelta(seconds=step_s * i),
                )
                for i in range(count)
            ],
        )


async def count(db: psycopg.AsyncConnection, network: str | None = None, symbol: str | None = None) -> int:
    row = await (
        await db.execute(
            "select count(*) as n from market.market_ctx "
            "where (%(n)s::text is null or source_network = %(n)s) "
            "and (%(s)s::text is null or symbol = %(s)s)",
            {"n": network, "s": symbol},
        )
    ).fetchone()
    return row["n"]


async def test_old_ctx_keeps_the_first_row_of_each_minute_per_series(own_db: psycopg.AsyncConnection) -> None:
    await ctx_rows(own_db, "mainnet", "BTC", OLD, 360, 10)
    await ctx_rows(own_db, "mainnet", "ETH", OLD, 360, 10)
    await ctx_rows(own_db, "testnet", "BTC", OLD, 360, 10)
    report = await run_retention(own_db, NOW)
    for network, symbol in (("mainnet", "BTC"), ("mainnet", "ETH"), ("testnet", "BTC")):
        assert await count(own_db, network, symbol) == 60
    kept = await (
        await own_db.execute("select count(*) as n from market.market_ctx where extract(second from ts) <> 0")
    ).fetchone()
    assert kept["n"] == 0
    assert report.market_ctx_deleted == 3 * 300


async def test_recent_ctx_and_the_exact_cutoff_row_are_untouched(own_db: psycopg.AsyncConnection) -> None:
    await ctx_rows(own_db, "mainnet", "BTC", CUTOFF, 30, 10)
    await ctx_rows(own_db, "mainnet", "BTC", NOW - timedelta(hours=1), 90, 10)
    before = await count(own_db)
    report = await run_retention(own_db, NOW)
    assert await count(own_db) == before
    assert report.market_ctx_deleted == 0


async def test_book_top_and_run_reads_are_pruned_by_age(own_db: psycopg.AsyncConnection) -> None:
    for days in (8, 6):
        await own_db.execute(
            "insert into market.book_top (source_network, symbol, ts, best_bid, best_ask, bids, asks) "
            "values ('mainnet', 'BTC', %s, 1, 2, '[]', '[]')",
            (NOW - timedelta(days=days),),
        )
    run = await (
        await own_db.execute(
            "insert into desk.runs (network, kind, symbol, as_of, model_profile, created_by) "
            "values ('paper', 'historical', 'BTC', %s, 'free', 't') returning id",
            (NOW,),
        )
    ).fetchone()
    for days in (40, 10):
        await own_db.execute(
            "insert into desk.run_reads (run_id, ref, table_name, row_key, data_ts, read_at) "
            "values (%s, 'r', 'market.candles', '{}', %s, %s)",
            (run["id"], NOW, NOW - timedelta(days=days)),
        )
    report = await run_retention(own_db, NOW)
    assert (report.book_top_deleted, report.run_reads_deleted) == (1, 1)
    assert report.db_size_mb > 0
