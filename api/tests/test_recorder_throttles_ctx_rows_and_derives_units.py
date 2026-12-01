from datetime import timedelta
from decimal import Decimal

import psycopg
import pytest
from lighter_fake import fixture, utc
from ws_fakes import open_pool

from desk.data.recorder import ContextWriter, ctx_row

T0 = utc(2026, 12, 1, 12)


def stats(**overrides: str) -> dict:
    base = dict(fixture("lighter/ws_market_stats.json")[1]["market_stats"])
    base.update(overrides)
    return base


async def rows(conn: psycopg.AsyncConnection) -> list[dict]:
    return await (await conn.execute("select * from market.market_ctx order by symbol, ts")).fetchall()


async def test_five_messages_inside_ten_seconds_store_one_row_per_symbol(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    writer = ContextWriter(pool, "mainnet", 10)
    for second in (0, 2, 4, 6, 8):
        await writer(
            "BTC", stats(), T0 + timedelta(seconds=second), T0 + timedelta(seconds=second, milliseconds=40)
        )
    await writer("ETH", stats(), T0 + timedelta(seconds=3), T0 + timedelta(seconds=3))
    await writer("BTC", stats(), T0 + timedelta(seconds=10), T0 + timedelta(seconds=10, milliseconds=40))
    async with pool.connection() as conn:
        stored = await rows(conn)
    assert [(r["symbol"], r["ts"]) for r in stored] == [
        ("BTC", T0),
        ("BTC", T0 + timedelta(seconds=10)),
        ("ETH", T0 + timedelta(seconds=3)),
    ]
    assert stored[0]["recv_ts"] == T0 + timedelta(milliseconds=40)
    await pool.close()


async def test_a_server_time_ahead_of_our_clock_is_clamped_to_receive_time(own_dsn: str) -> None:
    pool = await open_pool(own_dsn)
    await ContextWriter(pool, "mainnet", 10)("BTC", stats(), T0 + timedelta(seconds=5), T0)
    async with pool.connection() as conn:
        assert (await rows(conn))[0]["ts"] == T0
    await pool.close()


@pytest.mark.parametrize("mark", ["0", "0.0", ""])
async def test_a_zero_or_missing_mark_is_not_stored(own_dsn: str, mark: str) -> None:
    pool = await open_pool(own_dsn)
    writer = ContextWriter(pool, "mainnet", 10)
    await writer("BTC", stats(mark_price=mark), T0, T0)
    missing = stats()
    del missing["mark_price"]
    await writer("BTC", missing, T0 + timedelta(seconds=30), T0 + timedelta(seconds=30))
    async with pool.connection() as conn:
        assert await rows(conn) == []
    await pool.close()


def test_open_interest_and_funding_use_the_same_units_as_the_history_tables() -> None:
    raw = stats()
    row = ctx_row(raw)
    assert row["mark"] == Decimal(raw["mark_price"])
    assert row["oi_usd"] == Decimal(raw["open_interest_usd"])
    assert row["oi_base"] == Decimal(raw["open_interest_usd"]) / Decimal(raw["mark_price"])
    assert raw["current_funding_rate"] == "0.0011"
    assert row["funding_rate"] == Decimal("0.000011")
    assert row["index_price"] == Decimal(raw["index_price"])


def test_missing_optional_fields_become_nulls() -> None:
    row = ctx_row({"mark_price": "10"})
    assert row == {
        "mark": Decimal(10),
        "index_price": None,
        "funding_rate": None,
        "oi_usd": None,
        "oi_base": None,
    }
