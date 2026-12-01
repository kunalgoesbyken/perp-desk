from datetime import UTC, datetime
from decimal import Decimal

from psycopg import AsyncConnection

from desk.config import Network


def day_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


async def day_baseline(conn: AsyncConnection, network: Network, now: datetime) -> Decimal | None:
    row = await (
        await conn.execute(
            "select equity from desk.equity_snapshots where network = %s and ts >= %s order by ts limit 1",
            (network, day_start(now)),
        )
    ).fetchone()
    return row["equity"] if row else None


async def record_equity(conn: AsyncConnection, network: Network, equity: Decimal, now: datetime) -> None:
    async with conn.transaction():
        await conn.execute(
            "insert into desk.equity_snapshots (network, ts, equity) values (%s, %s, %s) "
            "on conflict do nothing",
            (network, now.astimezone(UTC), equity),
        )
