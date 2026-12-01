import io
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import structlog
from psycopg import AsyncConnection

from desk import config

log = structlog.get_logger()

COLUMNS = ("hour", "symbol", "open_interest", "mark_price", "open_interest_usd")


@dataclass
class OiResult:
    loaded: dict[date, int] = field(default_factory=dict)
    missing: dict[date, str] = field(default_factory=dict)


def _decimal(value: float) -> Decimal:
    return Decimal(str(value))


def _read_rows(content: bytes, symbols: Sequence[str]) -> list[dict]:
    import pyarrow.parquet as pq

    table = pq.read_table(io.BytesIO(content))
    absent = [c for c in COLUMNS if c not in table.column_names]
    if absent:
        raise ValueError(f"oi parquet is missing columns {absent}")
    wanted = set(symbols)
    return [r for r in table.select(list(COLUMNS)).to_pylist() if r["symbol"] in wanted]


async def _upsert(conn: AsyncConnection, source_network: str, rows: list[dict]) -> None:
    async with conn.cursor() as cur:
        await cur.executemany(
            "insert into market.oi_hourly (source_network, symbol, hour, oi_base, oi_usd, mark) "
            "values (%s, %s, %s, %s, %s, %s) on conflict (source_network, symbol, hour) do update "
            "set oi_base = excluded.oi_base, oi_usd = excluded.oi_usd, mark = excluded.mark "
            "where (market.oi_hourly.oi_base, market.oi_hourly.oi_usd, market.oi_hourly.mark) "
            "is distinct from (excluded.oi_base, excluded.oi_usd, excluded.mark)",
            [
                (
                    source_network,
                    r["symbol"],
                    r["hour"],
                    _decimal(r["open_interest"]),
                    _decimal(r["open_interest_usd"]),
                    _decimal(r["mark_price"]),
                )
                for r in rows
            ],
        )
    await conn.commit()


async def sync_oi(
    conn: AsyncConnection,
    client: httpx.AsyncClient,
    symbols: Sequence[str],
    days: int,
    today: date | None = None,
    *,
    source_network: str | None = None,
) -> OiResult:
    source_network = source_network or config.networks().reference_network
    template = config.desk()["backfill"]["oi_archive_url"]
    today = today or datetime.now(UTC).date()
    result = OiResult()
    for offset in range(days, 0, -1):
        day = today - timedelta(days=offset)
        try:
            response = await client.get(template.format(network=source_network, date=day.isoformat()))
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            result.missing[day] = str(exc.response.status_code)
            log.warning("oi.missing", day=day.isoformat(), status=exc.response.status_code)
            continue
        except httpx.TransportError as exc:
            result.missing[day] = type(exc).__name__
            log.warning("oi.missing", day=day.isoformat(), error=type(exc).__name__)
            continue
        rows = _read_rows(response.content, symbols)
        await _upsert(conn, source_network, rows)
        result.loaded[day] = len(rows)
        log.info("oi.loaded", day=day.isoformat(), rows=len(rows))
    return result
