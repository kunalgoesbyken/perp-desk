from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from psycopg import AsyncConnection

from desk.config import SourceNetwork


@dataclass(frozen=True)
class Mark:
    symbol: str
    px: Decimal
    ts: datetime
    recv_ts: datetime


@dataclass(frozen=True)
class Touch:
    symbol: str
    bid: Decimal
    ask: Decimal
    ts: datetime


def _mark(row: dict) -> Mark:
    return Mark(symbol=row["symbol"], px=row["mark"], ts=row["ts"], recv_ts=row["recv_ts"])


async def latest_mark(
    conn: AsyncConnection, source: SourceNetwork, symbol: str, at: datetime | None = None
) -> Mark | None:
    row = await (
        await conn.execute(
            "select symbol, mark, ts, recv_ts from market.market_ctx where source_network = %s "
            "and symbol = %s and (%s::timestamptz is null or ts <= %s) order by ts desc limit 1",
            (source, symbol, at, at),
        )
    ).fetchone()
    return _mark(row) if row else None


async def marks_between(
    conn: AsyncConnection, source: SourceNetwork, after: datetime, until: datetime
) -> list[Mark]:
    rows = await (
        await conn.execute(
            "select symbol, mark, ts, recv_ts from market.market_ctx where source_network = %s "
            "and ts > %s and ts <= %s order by ts, symbol",
            (source, after, until),
        )
    ).fetchall()
    return [_mark(r) for r in rows]


async def latest_touch(
    conn: AsyncConnection, source: SourceNetwork, symbol: str, at: datetime
) -> Touch | None:
    row = await (
        await conn.execute(
            "select symbol, best_bid, best_ask, ts from market.book_top where source_network = %s "
            "and symbol = %s and ts <= %s order by ts desc limit 1",
            (source, symbol, at),
        )
    ).fetchone()
    return Touch(row["symbol"], row["best_bid"], row["best_ask"], row["ts"]) if row else None


async def funding_rate(
    conn: AsyncConnection, source: SourceNetwork, symbol: str, at: datetime
) -> Decimal | None:
    row = await (
        await conn.execute(
            "select rate_per_hour from market.funding where source_network = %s and symbol = %s "
            "and time <= %s order by time desc limit 1",
            (source, symbol, at),
        )
    ).fetchone()
    return row["rate_per_hour"] if row else None
