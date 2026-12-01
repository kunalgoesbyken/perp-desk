from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import structlog
from psycopg import AsyncConnection, sql

from desk import config
from desk.data.lighter_rest import CandleRow, FundingRow, LighterRest, interval_delta
from desk.db import advisory_lock, advisory_unlock

log = structlog.get_logger()

LOCK_NAME = "desk.backfill"
FUNDING = "funding"

Row = CandleRow | FundingRow
Fetch = Callable[[str, datetime, datetime], Awaitable[Sequence[Row]]]
Store = Callable[[AsyncConnection, str, Sequence[Any]], Awaitable[int]]


class BackfillBusy(Exception):
    pass


@dataclass(frozen=True)
class Dataset:
    name: str
    table: sql.Identifier
    key_column: sql.Identifier
    interval: str | None
    step: timedelta
    lag: timedelta
    page: int
    fetch: Fetch
    store: Store


@dataclass
class BackfillResult:
    since: datetime
    until: datetime
    inserted: dict[str, int] = field(default_factory=dict)
    gaps: list[dict] = field(default_factory=list)
    late_start: dict[str, datetime] = field(default_factory=dict)


def last_closed_hour(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


async def store_candles(conn: AsyncConnection, source_network: str, rows: Sequence[CandleRow]) -> int:
    if not rows:
        return 0
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into market.candles (source_network, symbol, interval, open_time, close_time, "
            "open, high, low, close, volume_base, volume_quote) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict do nothing",
            [
                (
                    source_network,
                    r.symbol,
                    r.interval,
                    r.open_time,
                    r.close_time,
                    r.open,
                    r.high,
                    r.low,
                    r.close,
                    r.volume_base,
                    r.volume_quote,
                )
                for r in rows
            ],
        )
        return cur.rowcount


async def store_funding(conn: AsyncConnection, source_network: str, rows: Sequence[FundingRow]) -> int:
    if not rows:
        return 0
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into market.funding (source_network, symbol, time, rate_per_hour) "
            "values (%s, %s, %s, %s) on conflict do nothing",
            [(source_network, r.symbol, r.time, r.rate_per_hour) for r in rows],
        )
        return cur.rowcount


def datasets(rest: LighterRest, intervals: Sequence[str]) -> dict[str, Dataset]:
    cfg = config.desk()["backfill"]

    def candles(interval: str) -> Dataset:
        return Dataset(
            name=f"candles_{interval}",
            table=sql.Identifier("market", "candles"),
            key_column=sql.Identifier("open_time"),
            interval=interval,
            step=interval_delta(interval),
            lag=interval_delta(interval),
            page=cfg["candles_per_page"],
            fetch=lambda symbol, start, end: rest.candles(symbol, interval, start, end),
            store=store_candles,
        )

    funding_interval = cfg["funding_interval"]
    result = {ds.name: ds for ds in map(candles, intervals)}
    result[FUNDING] = Dataset(
        name=FUNDING,
        table=sql.Identifier("market", "funding"),
        key_column=sql.Identifier("time"),
        interval=None,
        step=interval_delta(funding_interval),
        lag=timedelta(0),
        page=cfg["funding_per_page"],
        fetch=lambda symbol, start, end: rest.fundings(symbol, funding_interval, start, end),
        store=store_funding,
    )
    return result


async def _edge(
    conn: AsyncConnection, ds: Dataset, source_network: str, symbol: str, aggregate: Literal["min", "max"]
) -> datetime | None:
    query = sql.SQL("select {agg}({col}) as t from {tbl} where source_network = %s and symbol = %s").format(
        agg=sql.SQL(aggregate), col=ds.key_column, tbl=ds.table
    )
    args: list = [source_network, symbol]
    if ds.interval:
        query += sql.SQL(" and interval = %s")
        args.append(ds.interval)
    row = await (await conn.execute(query, args)).fetchone()
    return row["t"]


def _due(ds: Dataset, latest: datetime, now: datetime) -> bool:
    return latest + ds.step + ds.lag <= now


async def _cursor(conn: AsyncConnection, ds: Dataset, source_network: str, symbol: str) -> datetime | None:
    row = await (
        await conn.execute(
            "select cursor_time from market.backfill_progress "
            "where source_network = %s and symbol = %s and dataset = %s",
            (source_network, symbol, ds.name),
        )
    ).fetchone()
    return row["cursor_time"] if row else None


async def _save_cursor(
    conn: AsyncConnection, ds: Dataset, source_network: str, symbol: str, cursor: datetime, done: bool
) -> None:
    await conn.execute(
        "insert into market.backfill_progress (source_network, symbol, dataset, cursor_time, done) "
        "values (%s, %s, %s, %s, %s) on conflict (source_network, symbol, dataset) do update "
        "set cursor_time = least(market.backfill_progress.cursor_time, excluded.cursor_time), "
        "done = excluded.done, updated_at = now()",
        (source_network, symbol, ds.name, cursor, done),
    )


async def fetch_window(
    conn: AsyncConnection,
    ds: Dataset,
    source_network: str,
    symbol: str,
    start: datetime,
    end: datetime,
    cutoff: datetime,
    *,
    track_progress: bool = False,
) -> int:
    inserted = 0
    while start <= end:
        rows = list(await ds.fetch(symbol, start, end))
        usable = [r for r in rows if r.available_at <= cutoff]
        reached_start = len(rows) < ds.page
        async with conn.transaction():
            inserted += await ds.store(conn, source_network, usable)
            if track_progress and rows:
                oldest = min(r.key_time for r in rows)
                await _save_cursor(conn, ds, source_network, symbol, oldest, reached_start)
        if reached_start:
            break
        end = min(r.key_time for r in rows) - ds.step
    return inserted


async def _backfill_series(
    conn: AsyncConnection, ds: Dataset, source_network: str, symbol: str, since: datetime, until: datetime
) -> int:
    cursor = await _cursor(conn, ds, source_network, symbol)
    if cursor is None:
        return await fetch_window(conn, ds, source_network, symbol, since, until, until, track_progress=True)
    inserted = 0
    latest = await _edge(conn, ds, source_network, symbol, "max")
    if latest is not None and _due(ds, latest, until):
        inserted += await fetch_window(conn, ds, source_network, symbol, latest + ds.step, until, until)
    if cursor > since:
        inserted += await fetch_window(
            conn, ds, source_network, symbol, since, cursor - ds.step, until, track_progress=True
        )
    return inserted


async def _open_gaps(
    conn: AsyncConnection, source_network: str, symbols: Sequence[str], names: Sequence[str], since: datetime
) -> list[dict]:
    cursor = await conn.execute(
        "select symbol, dataset, gap_start, gap_end from market.data_gaps "
        "where source_network = %s and symbol = any(%s) and dataset = any(%s) and gap_end > %s "
        "order by dataset, symbol, gap_start",
        (source_network, list(symbols), list(names), since),
    )
    return await cursor.fetchall()


@asynccontextmanager
async def _exclusive(conn: AsyncConnection):
    if not await advisory_lock(conn, LOCK_NAME):
        await conn.rollback()
        raise BackfillBusy("another backfill is running")
    await conn.commit()
    try:
        yield
    finally:
        await advisory_unlock(conn, LOCK_NAME)


async def backfill(
    conn: AsyncConnection,
    rest: LighterRest,
    symbols: Sequence[str],
    intervals: Sequence[str],
    days: int,
    until: datetime | None = None,
    *,
    source_network: str | None = None,
) -> BackfillResult:
    source_network = source_network or config.networks().reference_network
    until = until or last_closed_hour(datetime.now(UTC))
    since = until - timedelta(days=days)
    result = BackfillResult(since=since, until=until)
    sets = datasets(rest, intervals)
    async with _exclusive(conn):
        for ds in sets.values():
            for symbol in symbols:
                inserted = await _backfill_series(conn, ds, source_network, symbol, since, until)
                result.inserted[f"{ds.name}:{symbol}"] = inserted
                log.info("backfill.series", dataset=ds.name, symbol=symbol, inserted=inserted)
        for gap in await _open_gaps(conn, source_network, symbols, list(sets), since):
            ds = sets[gap["dataset"]]
            await fetch_window(
                conn, ds, source_network, gap["symbol"], gap["gap_start"], gap["gap_end"] - ds.step, until
            )
        result.gaps = await _open_gaps(conn, source_network, symbols, list(sets), since)
        for ds in sets.values():
            for symbol in symbols:
                first = await _edge(conn, ds, source_network, symbol, "min")
                if first is not None and first > since + ds.step:
                    result.late_start[f"{ds.name}:{symbol}"] = first
    for gap in result.gaps:
        log.warning("backfill.gap", **{k: str(v) for k, v in gap.items()})
    return result


async def heal_since_last(
    conn: AsyncConnection,
    rest: LighterRest,
    symbols: Sequence[str],
    intervals: Sequence[str],
    now: datetime | None = None,
    *,
    source_network: str | None = None,
    seed_lookback: timedelta | None = None,
) -> dict[str, int]:
    source_network = source_network or config.networks().reference_network
    now = now or datetime.now(UTC)
    healed: dict[str, int] = {}
    for ds in datasets(rest, intervals).values():
        for symbol in symbols:
            latest = await _edge(conn, ds, source_network, symbol, "max")
            if latest is None and seed_lookback is None:
                continue
            if latest is not None and not _due(ds, latest, now):
                continue
            start = now - seed_lookback if latest is None else latest + ds.step
            inserted = await fetch_window(conn, ds, source_network, symbol, start, now, now)
            healed[f"{ds.name}:{symbol}"] = inserted
    log.info("backfill.heal", **{k: v for k, v in healed.items() if v})
    return healed
