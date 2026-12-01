from datetime import datetime, timedelta

import structlog
from psycopg import AsyncConnection
from pydantic import BaseModel

from desk import config
from desk.data.quality import db_size_mb

log = structlog.get_logger()


class RetentionReport(BaseModel):
    market_ctx_deleted: int
    book_top_deleted: int
    run_reads_deleted: int
    db_size_mb: float


async def _delete(conn: AsyncConnection, query: str, args: dict) -> int:
    cur = await conn.execute(query, args)
    return cur.rowcount


async def run_retention(conn: AsyncConnection, now: datetime) -> RetentionReport:
    cfg = config.desk()["retention"]
    ctx = await _delete(
        conn,
        "delete from market.market_ctx m using ("
        "select source_network, symbol, ts, row_number() over ("
        "partition by source_network, symbol, date_trunc('minute', ts) order by ts) as rn "
        "from market.market_ctx where ts < %(cutoff)s) d "
        "where m.source_network = d.source_network and m.symbol = d.symbol and m.ts = d.ts and d.rn > 1",
        {"cutoff": now - timedelta(days=cfg["market_ctx_full_days"])},
    )
    book = await _delete(
        conn,
        "delete from market.book_top where ts < %(cutoff)s",
        {"cutoff": now - timedelta(days=cfg["book_top_days"])},
    )
    reads = await _delete(
        conn,
        "delete from desk.run_reads where read_at < %(cutoff)s",
        {"cutoff": now - timedelta(days=cfg["run_reads_days"])},
    )
    await conn.commit()
    report = RetentionReport(
        market_ctx_deleted=ctx,
        book_top_deleted=book,
        run_reads_deleted=reads,
        db_size_mb=await db_size_mb(conn),
    )
    log.info("retention.done", **report.model_dump())
    return report
