from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from pydantic import BaseModel

from desk import config

BYTES_PER_MB = 1024 * 1024


class FeedHealth(BaseModel):
    source_network: str
    channel: str
    symbol: str
    last_msg_at: datetime | None
    age_s: float | None
    stale_s: float | None
    stale: bool
    last_error: str | None
    last_error_at: datetime | None


class GapRow(BaseModel):
    source_network: str
    symbol: str
    dataset: str
    gap_start: datetime
    gap_end: datetime


class Health(BaseModel):
    feeds: list[FeedHealth]
    gaps: list[GapRow]
    db_size_mb: float
    db_size_alert: bool


async def db_size_mb(conn: AsyncConnection) -> float:
    row = await (await conn.execute("select pg_database_size(current_database()) as bytes")).fetchone()
    return row["bytes"] / BYTES_PER_MB


def _feed(row: dict, now: datetime, limits: dict[str, float]) -> FeedHealth:
    limit = limits.get(row["channel"])
    age = (now - row["last_msg_at"]).total_seconds() if row["last_msg_at"] else None
    stale = limit is not None and (age is None or age > limit)
    return FeedHealth(**row, age_s=age, stale_s=limit, stale=stale)


async def health(conn: AsyncConnection, now: datetime) -> Health:
    cfg = config.desk()
    limits = cfg["recorder"]["stale_s"]
    feeds = await (
        await conn.execute(
            "select source_network, channel, symbol, last_msg_at, last_error, last_error_at "
            "from market.feed_status order by source_network, channel, symbol"
        )
    ).fetchall()
    window_start = now - timedelta(days=cfg["backfill"]["days"])
    gaps = await (
        await conn.execute(
            "select source_network, symbol, dataset, gap_start, gap_end from market.data_gaps "
            "where gap_end > %s order by dataset, symbol, gap_start",
            (window_start,),
        )
    ).fetchall()
    size = await db_size_mb(conn)
    return Health(
        feeds=[_feed(r, now, limits) for r in feeds],
        gaps=[GapRow(**g) for g in gaps],
        db_size_mb=size,
        db_size_alert=size > cfg["retention"]["db_size_alert_mb"],
    )


def utcnow() -> datetime:
    return datetime.now(UTC)


class FeedStatus:
    def __init__(
        self,
        pool: Any,
        source_network: str,
        every_s: float,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._pool = pool
        self._network = source_network
        self._every = timedelta(seconds=every_s)
        self._clock = clock
        self._last_write: dict[tuple[str, str], datetime] = {}

    async def seen(self, channel: str, symbol: str = "") -> None:
        now = self._clock()
        key = (channel, symbol)
        previous = self._last_write.get(key)
        if previous is not None and now - previous < self._every:
            return
        self._last_write[key] = now
        await self._write(
            "insert into market.feed_status (source_network, channel, symbol, last_msg_at) "
            "values (%s, %s, %s, %s) on conflict (source_network, channel, symbol) do update "
            "set last_msg_at = excluded.last_msg_at",
            (self._network, channel, symbol, now),
        )

    async def error(self, channel: str, symbol: str, message: str) -> None:
        await self._write(
            "insert into market.feed_status (source_network, channel, symbol, last_error, last_error_at) "
            "values (%s, %s, %s, %s, %s) on conflict (source_network, channel, symbol) do update "
            "set last_error = excluded.last_error, last_error_at = excluded.last_error_at",
            (self._network, channel, symbol, message, self._clock()),
        )

    async def register(self, feeds: list[tuple[str, str]]) -> None:
        for channel, symbol in feeds:
            await self._write(
                "insert into market.feed_status (source_network, channel, symbol) values (%s, %s, %s) "
                "on conflict do nothing",
                (self._network, channel, symbol),
            )

    async def _write(self, query: str, args: tuple) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(query, args)
            await conn.commit()
